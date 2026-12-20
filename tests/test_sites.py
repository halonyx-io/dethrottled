"""Site routes (sites.py), block recognition and the www twin for browser reads.

Measured on live 1.8.10, 16 Nov 2026.
"""
import json
from types import SimpleNamespace

import pytest
from test_fetch_internals import ARTICLE, tier

from dethrottled import challenges, sites
from dethrottled import extract as extract_module
from dethrottled import fetch as f
from dethrottled.urls import host_family


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(f, "_throttle", lambda domain: None)
    monkeypatch.setattr(f, "RENDER_URL", "http://renderer.invalid")
    monkeypatch.setattr(f, "TLS_HEDGE_SECONDS", 0)
    monkeypatch.setattr(sites, "_se_backoff_until", 0.0)
    monkeypatch.setattr(sites, "_gh_api_until", 0.0)
    monkeypatch.setattr(sites, "_crates_next", 0.0)
    sites._rested.clear()
    f._tier_rest.clear()


def reply(status=200, body=None, text=None, headers=None):
    return SimpleNamespace(status_code=status, headers=headers or {},
                           text=text if text is not None else json.dumps(body or {}),
                           json=lambda: body or {})


# ── pins ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url, step", [
    ("https://www.booking.com/hotel/gb/x.html", "headed"),
    ("https://openai.com/index/x/", "tls"),
    ("https://learn.microsoft.com/en-us/x", "render"),
    ("https://www.microsoft.com/en-us/x", "tls"),
    ("https://en.wikipedia.org/wiki/X", None),
])
def test_pins_match_the_most_specific_host(url, step):
    assert sites.pinned_step(url) == step


def test_a_pinned_step_goes_first_and_the_ladder_still_follows(monkeypatch):
    order = []

    def step(name, payload):
        def run(url, *a, **k):
            order.append(name)
            return payload, "", url
        return run
    monkeypatch.setattr(f, "_tier_direct", step("direct", {"html": ARTICLE}))
    monkeypatch.setattr(f, "_tier_tls", step("tls", {}))
    result = f.fetch_and_extract("https://openai.com/index/a-post/", max_chars=5000)
    assert order == ["tls", "direct"] and result["tier"] == "direct"


# ── readers ────────────────────────────────────────────────────────────────

def test_stackexchange_reads_question_and_answers(monkeypatch):
    def get(url, params=None, **kwargs):
        if url.endswith("/questions/11227809"):
            return reply(body={"items": [{"title": "Why is a sorted array faster?",
                                          "body": "<p>Branch <code>prediction</code>?</p>",
                                          "score": 27000, "tags": ["java", "c++"],
                                          "creation_date": 1340805096, "answer_count": 25,
                                          "owner": {"display_name": "GManNickG"},
                                          "link": "https://stackoverflow.com/q/11227809"}],
                                  "quota_remaining": 298})
        return reply(body={"items": [{"body": "<p>You are a victim of branch prediction.</p>"
                                              "<pre><code>if (x)\n  y();</code></pre>",
                                      "score": 35000, "is_accepted": True,
                                      "owner": {"display_name": "Mysticial"},
                                      "creation_date": 1340805400}], "quota_remaining": 297})
    monkeypatch.setattr(sites.requests, "get", get)
    payload = sites.read_stackexchange(
        "https://stackoverflow.com/questions/11227809/why-is-processing-a-sorted-array-faster")
    text = payload["text"]
    assert payload["title"] == "Why is a sorted array faster?"
    assert "victim of branch prediction" in text and "if (x)\n  y();" in text
    assert "(accepted)" in text and "CC BY-SA" in text and "1 of 25 answers" in text
    assert payload["page_metadata"]["published"] == "2012-06-27"


def test_stackexchange_backoff_hands_over_to_the_ladder(monkeypatch):
    monkeypatch.setattr(sites.requests, "get", lambda url, params=None, **k: reply(
        400, body={"error_id": 502, "error_name": "throttle_violation"}))
    name, run = sites.reader_for("https://superuser.com/questions/1/x")
    payload, reason, _ = run()
    assert name == "stackexchange" and payload == {}
    assert reason == "api_stackexchange_unavailable:stackexchange_throttle_violation"


def test_a_question_the_api_does_not_know_ends_the_read(monkeypatch):
    """1.10.1: the API answered "not found" in 0.3 s, then the browser spent up
    to 15 s behind Cloudflare for the same answer (or never got past it)."""
    from dethrottled import server as srv
    monkeypatch.setattr(sites.requests, "get", lambda url, params=None, **k: reply(
        body={"items": [], "quota_remaining": 290}))
    def forbidden(*a, **k):
        raise AssertionError("no other tier may run")
    for name in ("_tier_direct", "_tier_tls", "_tier_render", "_tier_headed"):
        monkeypatch.setattr(f, name, forbidden)
    result = f.fetch_and_extract("https://stackoverflow.com/questions/987654321/gone")
    assert not result["ok"]
    attempts = result["acquisition_attempts"]
    assert attempts[0]["reason"].endswith("stackexchange_question_not_found")
    assert {a["reason"] for a in attempts[1:]} == {"not_found_by_site_api"}
    kind, sentence = srv._failure_kind(result, attempts)
    assert kind == "not_found" and "site's own API" in sentence


def test_an_impossible_question_id_ends_the_read_without_a_request(monkeypatch):
    def no_request(*a, **k):
        raise AssertionError("an id over 2^31-1 cannot exist")
    monkeypatch.setattr(sites.requests, "get", no_request)
    name, run = sites.reader_for("https://stackoverflow.com/questions/99999999999/zz")
    assert run()[1].endswith("stackexchange_question_not_found")
    assert sites.reader_for("https://stackoverflow.com/a/99999999999")[1]()[1].endswith(
        "stackexchange_answer_not_found")


def test_a_repository_the_github_api_does_not_know_ends_the_read(monkeypatch):
    """1.11: GitHub's repository API answers 404 exactly when the public page
    does (missing or private); the renderer then spent 1.7 s for the same 404."""
    from dethrottled import server as srv
    monkeypatch.setattr(sites, "_gh_api_until", 0.0)
    monkeypatch.setattr(sites.requests, "get", lambda url, params=None, **k: reply(404))
    def forbidden(*a, **k):
        raise AssertionError("no other tier may run")
    for name in ("_tier_direct", "_tier_tls", "_tier_render", "_tier_headed"):
        monkeypatch.setattr(f, name, forbidden)
    result = f.fetch_and_extract("https://github.com/zz-no-owner/zz-no-repo")
    attempts = result["acquisition_attempts"]
    assert not result["ok"] and attempts[0]["reason"].endswith("github_repo_not_found")
    assert {a["reason"] for a in attempts[1:]} == {"not_found_by_site_api"}
    kind, sentence = srv._failure_kind(result, attempts)
    assert kind == "not_found" and "private" in sentence


def test_unix_stackexchange_and_answer_links_are_recognised():
    unix = sites.reader_for("https://unix.stackexchange.com/questions/635016/x")
    assert unix[0] == "stackexchange"
    assert sites.reader_for("https://stackoverflow.com/a/11227902")[0] == "stackexchange"
    assert sites.reader_for("https://stackoverflow.com/users/1/x") is None


def test_pubmed_reads_the_abstract(monkeypatch):
    def get(url, params=None, **kwargs):
        if "efetch" in url:
            return reply(text="1. Methods Mol Biol. 2019. Molegro Virtual Docker for Docking. "
                              "Abstract text that is long enough to count as the abstract.")
        return reply(body={"result": {"31452104": {"title": "Molegro Virtual Docker",
                                                   "sortpubdate": "2019/09/26 00:00"}}})
    monkeypatch.setattr(sites.requests, "get", get)
    monkeypatch.setattr(sites, "_ncbi_next", 0.0)
    payload = sites.read_pubmed("https://pubmed.ncbi.nlm.nih.gov/31452104/")
    assert payload["title"] == "Molegro Virtual Docker"
    assert payload["page_metadata"]["published"] == "2019-09-26"


def test_github_repo_reads_readme_and_survives_api_quota(monkeypatch):
    def get(url, **kwargs):
        if url.startswith("https://api.github.com"):
            return reply(403, headers={"X-RateLimit-Reset": "9999999999"})
        if url.endswith("/HEAD/README.md"):
            return reply(text="# Requests\nHTTP for Humans.")
        return reply(404, text="")
    monkeypatch.setattr(sites.requests, "get", get)
    payload = sites.read_github("https://github.com/psf/requests")
    assert "HTTP for Humans" in payload["text"]
    assert payload["warnings"] == ["github_api_quota_exhausted; repository details omitted"]


def test_github_pages_that_are_not_repos_or_files_use_the_page():
    assert sites.reader_for("https://github.com/psf/requests/issues") is None
    assert sites.reader_for("https://github.com/python/cpython/discussions/100") is None
    assert sites.reader_for("https://github.com/psf/requests/issues/1")
    assert sites.reader_for("https://github.com/features/actions") is None
    assert sites.reader_for("https://github.com/psf/requests/blob/main/src/requests/api.py")


def test_paper_metadata_is_marked_partial(monkeypatch):
    monkeypatch.setattr(sites.requests, "get", lambda url, params=None, **k: reply(body={
        "message": {"items": [{"title": ["Deep learning in neural networks"],
                               "author": [{"given": "J", "family": "Schmidhuber"}],
                               "issued": {"date-parts": [[2015, 1, 1]]},
                               "container-title": ["Neural Networks"], "DOI": "10.1016/x",
                               "abstract": "<jats:p>An overview.</jats:p>"}]}}))
    payload = sites.read_sciencedirect(
        "https://www.sciencedirect.com/science/article/pii/S0893608014002135")
    assert payload["content_status"] == "partial" and payload["source_partial"]
    assert payload["extraction"]["partial"] and "An overview." in payload["text"]


def test_a_failing_reader_falls_back_to_the_ladder(monkeypatch):
    monkeypatch.setattr(sites.requests, "get", lambda *a, **k: reply(500, body={}))
    monkeypatch.setattr(f, "_tier_direct", tier(html=ARTICLE))
    result = f.fetch_and_extract("https://www.npmjs.com/package/react", max_chars=5000)
    tiers = [a["tier"] for a in result["acquisition_attempts"]]
    assert result["ok"] and tiers[0] == "api:npm" and "direct" in tiers


def test_a_reader_result_is_used_with_its_title(monkeypatch):
    monkeypatch.setattr(sites, "read_npm", lambda url: sites._result(
        "# react 19\n" + "A JavaScript library for building user interfaces. " * 10,
        title="react 19", source="registry.npmjs.org", method="npm"))
    monkeypatch.setattr(f, "_tier_direct", lambda *a, **k: pytest.fail("ladder not needed"))
    result = f.fetch_and_extract("https://www.npmjs.com/package/react", max_chars=5000)
    assert result["tier"] == "api:npm" and result["title"] == "react 19"


# ── 1.12.0 readers ─────────────────────────────────────────────────────────
# Measured on live 1.11.4, 20 Dec 2026 (see the module docstring).

def routes(table):
    """A fake requests.get answering by URL prefix; anything else is a 404."""
    def get(url, params=None, **kwargs):
        for prefix, answer in table.items():
            if url.startswith(prefix):
                return answer(url, params) if callable(answer) else answer
        return reply(404, text="")
    return get


def test_github_issue_reads_the_conversation(monkeypatch):
    monkeypatch.setattr(sites.requests, "get", routes({
        "https://api.github.com/repos/psf/requests/issues/6700/comments": reply(body=[
            {"user": {"login": "sigmavirus24"}, "created_at": "2024-05-13T01:00:00Z",
             "body": "Thanks, merging."}]),
        "https://api.github.com/repos/psf/requests/issues/6700": reply(body={
            "title": "Use an invalid URI", "state": "closed", "comments": 1,
            "created_at": "2024-05-12T10:00:00Z", "user": {"login": "franekmagiera"},
            "pull_request": {"merged_at": "2024-05-13T02:00:00Z"},
            "labels": [{"name": "tests"}], "body": "Context in urllib3#3392."}),
    }))
    payload = sites.read_github("https://github.com/psf/requests/pull/6700")
    text = payload["text"]
    assert payload["title"] == "psf/requests#6700: Use an invalid URI"
    assert "Pull request, merged, opened 2024-05-12 by franekmagiera. Labels: tests" in text
    assert "Context in urllib3#3392." in text and "## sigmavirus24, 2024-05-13" in text
    assert "Thanks, merging." in text and payload["page_metadata"]["published"] == "2024-05-12"


def test_an_issue_the_github_api_does_not_know_ends_the_read(monkeypatch):
    monkeypatch.setattr(sites.requests, "get", lambda *a, **k: reply(404))
    for name in ("_tier_direct", "_tier_tls", "_tier_render", "_tier_headed"):
        monkeypatch.setattr(f, name, lambda *a, **k: pytest.fail("no other tier may run"))
    result = f.fetch_and_extract("https://github.com/psf/requests/issues/99999999")
    assert not result["ok"]
    assert result["acquisition_attempts"][0]["reason"].endswith("github_issue_not_found")


def test_bluesky_reads_the_post_its_parents_and_top_replies(monkeypatch):
    def post(handle, text, likes=0, **extra):
        return {"author": {"handle": handle, "displayName": handle.split(".")[0].title()},
                "record": {"text": text, "createdAt": "2024-10-17T07:06:51Z"},
                "likeCount": likes, "repostCount": 0, "replyCount": 0, **extra}
    thread = {"thread": {
        "post": post("bsky.app", "Bluesky is an open social network.", 900,
                     embed={"images": [{"alt": "A butterfly logo"}]}),
        "parent": {"post": post("jay.bsky.team", "What is Bluesky?")},
        "replies": [{"post": post("a.bsky.social", "Quiet reply", 1)},
                    {"post": post("b.bsky.social", "Loud reply", 50)}]}}
    seen = {}

    def answer(url, params):
        seen.update(params)
        return reply(body=thread)
    monkeypatch.setattr(sites.requests, "get", routes({"https://public.api.bsky.app/": answer}))
    payload = sites.read_bluesky("https://bsky.app/profile/bsky.app/post/3l6oveex3ii2l")
    text = payload["text"]
    assert seen["uri"] == "at://bsky.app/app.bsky.feed.post/3l6oveex3ii2l"
    assert text.index("What is Bluesky?") < text.index("open social network")
    assert "[Image: A butterfly logo]" in text
    assert text.index("Loud reply") < text.index("Quiet reply")
    assert payload["page_metadata"]["published"] == "2024-10-17"


def test_a_deleted_bluesky_post_ends_the_read(monkeypatch):
    monkeypatch.setattr(sites.requests, "get", lambda *a, **k: reply(
        400, body={"error": "NotFound", "message": "Post not found"}))
    name, run = sites.reader_for("https://bsky.app/profile/x.bsky.social/post/3abc")
    assert run()[1].endswith("bluesky_post_not_found")


@pytest.mark.parametrize("url, status", [
    ("https://mastodon.social/@Gargron/117741784036639584", "117741784036639584"),
    ("https://fosstodon.org/@someone@mastodon.social/113000000000000001", "113000000000000001"),
    ("https://mastodon.social/users/Gargron/statuses/117741784036639584",
     "117741784036639584"),
    ("https://truthsocial.com/@realDonaldTrump/posts/117576618491350292",
     "117576618491350292"),
])
def test_mastodon_posts_on_any_server_are_recognised(url, status):
    assert sites.reader_for(url)[0] == "mastodon"
    assert sites._MASTODON.match(sites.urlparse(url).path).group(1) == status


@pytest.mark.parametrize("url", [
    "https://medium.com/@someone/a-story-title-1a2b3c4d5e6f",
    "https://mastodon.social/@Gargron",
    "https://example.com/@team/12345",
])
def test_pages_that_only_look_like_mastodon_are_left_alone(url):
    hit = sites.reader_for(url)
    assert hit is None or hit[0] != "mastodon"


def test_mastodon_reads_the_post_and_its_replies(monkeypatch):
    status = {"id": "1", "url": "https://mastodon.social/@Gargron/1",
              "content": "<p>Still can&#39;t decide.</p>", "created_at": "2026-12-06T10:00:00Z",
              "account": {"acct": "Gargron", "display_name": "Eugen Rochko"},
              "media_attachments": [{"type": "image", "description": "A blu-ray"}],
              "favourites_count": 5, "reblogs_count": 1, "replies_count": 1}
    reply_status = {**status, "content": "<p>Get one.</p>",
                    "account": {"acct": "fan@example.org", "display_name": "Fan"}}
    monkeypatch.setattr(sites.requests, "get", routes({
        "https://mastodon.social/api/v1/statuses/117741784036639584/context": reply(
            body={"ancestors": [], "descendants": [reply_status]}),
        "https://mastodon.social/api/v1/statuses/117741784036639584": reply(body=status),
    }))
    payload = sites.read_mastodon("https://mastodon.social/@Gargron/117741784036639584")
    text = payload["text"]
    assert "Still can't decide." in text and "[Image: A blu-ray]" in text
    assert "## Replies" in text and "Get one." in text and payload["warnings"] == []


def test_a_refused_endpoint_rests_and_the_site_reads_as_if_it_had_no_reader(monkeypatch):
    """Truth Social answered 403 from two unrelated networks on 20 Dec 2026: the
    first read pays one refused call, the next ones are planned without it."""
    calls = []

    def refuse(url, **kwargs):
        calls.append(url)
        return reply(403, text="")
    monkeypatch.setattr(sites.requests, "get", refuse)
    url = "https://truthsocial.com/@realDonaldTrump/posts/117576618491350292"
    name, run = sites.reader_for(url)
    assert run()[1] == "api_mastodon_unavailable:mastodon_refused_http_403"
    assert sites.reader_for(url) is None and len(calls) == 1
    # Per host: another Mastodon server still has its reader.
    assert sites.reader_for("https://mastodon.social/@Gargron/117741784036639584")


def test_an_unreachable_endpoint_rests_too(monkeypatch):
    def refused(*a, **k):
        raise sites.requests.ConnectionError("connection refused")
    monkeypatch.setattr(sites.requests, "get", refused)
    url = "https://openlibrary.org/works/OL45804W"
    assert sites.reader_for(url)[1]()[1] == "api_openlibrary_failed:ConnectionError"
    assert sites.reader_for(url) is None


def test_crates_reads_the_crate_and_its_readme(monkeypatch):
    monkeypatch.setattr(sites.requests, "get", routes({
        "https://crates.io/api/v1/crates/serde": reply(body={
            "crate": {"name": "serde", "description": "A serialization framework",
                      "default_version": "1.0.230", "downloads": 1970181157,
                      "updated_at": "2026-12-08T00:00:00Z", "repository": "https://x"},
            "versions": [{"num": "1.0.230", "license": "MIT OR Apache-2.0",
                          "created_at": "2026-12-08T00:00:00Z"}]}),
        "https://static.crates.io/readmes/serde/serde-1.0.230.html": reply(
            text="<h1>Serde</h1><p>Serialize everything.</p>"),
    }))
    payload = sites.read_crates("https://crates.io/crates/serde")
    assert payload["title"] == "serde 1.0.230"
    assert "Licence MIT OR Apache-2.0" in payload["text"]
    assert "Serialize everything." in payload["text"]


def test_a_crate_that_does_not_exist_ends_the_read(monkeypatch):
    monkeypatch.setattr(sites.requests, "get", lambda *a, **k: reply(404))
    assert sites.reader_for("https://crates.io/crates/zz-none")[1]()[1].endswith(
        "crates_package_not_found")


def test_gitlab_project_and_file(monkeypatch):
    monkeypatch.setattr(sites.requests, "get", routes({
        "https://gitlab.com/api/v4/projects/gitlab-org%2Fgitlab-runner": reply(body={
            "path_with_namespace": "gitlab-org/gitlab-runner", "description": "Runs CI jobs",
            "star_count": 2604, "forks_count": 2799, "last_activity_at": "2026-12-20T00:00:00Z",
            "readme_url": "https://gitlab.com/gitlab-org/gitlab-runner/-/blob/main/README.md"}),
        "https://gitlab.com/gitlab-org/gitlab-runner/-/raw/main/README.md": reply(
            text="# GitLab Runner\nRuns your jobs."),
    }))
    project = sites.read_gitlab("https://gitlab.com/gitlab-org/gitlab-runner")
    assert "Runs CI jobs" in project["text"] and "Runs your jobs." in project["text"]
    file = sites.read_gitlab("https://gitlab.com/gitlab-org/gitlab-runner/-/blob/main/README.md")
    assert file["title"] == "gitlab-org/gitlab-runner: README.md"
    # Issues need a sign-in for their comments on the API: the page reads them.
    assert sites.reader_for("https://gitlab.com/gitlab-org/gitlab/-/issues/1") is None


def test_archive_prefers_its_own_ocr_text_and_skips_metadata_files(monkeypatch):
    monkeypatch.setattr(sites.requests, "get", routes({
        "https://archive.org/metadata/alicesadventures00carr": reply(body={
            "metadata": {"title": "Alice's adventures", "creator": "Carroll, Lewis",
                         "date": "1866-01-01", "mediatype": "texts"},
            "files": [{"name": "x_meta.txt", "format": "Metadata", "size": "900"},
                      {"name": "alice.txt", "format": "Text", "size": "1000"},
                      {"name": "alicesadventures00carr_djvu.txt", "format": "DjVuTXT",
                       "size": "398292"}]}),
        "https://archive.org/download/alicesadventures00carr/alicesadventures00carr_djvu.txt":
            reply(text="Alice was beginning to get very tired."),
    }))
    payload = sites.read_archive("https://archive.org/details/alicesadventures00carr")
    assert "Full text (the Archive's OCR):" in payload["text"]
    assert "very tired" in payload["text"] and payload["content_status"] == "complete"
    assert payload["page_metadata"]["published"] == "1866-01-01"


def test_biorxiv_reads_the_version_in_the_url(monkeypatch):
    monkeypatch.setattr(sites.requests, "get", routes({
        "https://api.biorxiv.org/details/biorxiv/10.1101/2020.03.22.002386": reply(body={
            "collection": [{"version": "1", "title": "Old", "date": "2020-03-22"},
                           {"version": "4", "title": "A SARS-CoV-2 map", "authors": "Gordon",
                            "date": "2020-03-27", "category": "systems biology",
                            "abstract": "We map interactions.", "published": "NA"}]}),
    }))
    payload = sites.read_biorxiv("https://www.biorxiv.org/content/10.1101/2020.03.22.002386v4")
    assert payload["title"] == "A SARS-CoV-2 map" and "We map interactions." in payload["text"]
    assert "content/10.1101/2020.03.22.002386v4.full" in payload["text"]


def test_reddit_reads_the_thread(monkeypatch):
    listing = [{"data": {"children": [{"data": {
        "title": "Python 3.14 is out", "subreddit": "Python", "author": "op",
        "score": 900, "num_comments": 2, "created_utc": 1734000000, "is_self": True,
        "selftext": "Free threading!", "permalink": "/r/Python/comments/abc123/x/"}}]}},
        {"data": {"children": [{"kind": "t1", "data": {
            "author": "a", "score": 50, "body": "Finally.",
            "replies": {"data": {"children": [{"kind": "t1", "data": {
                "author": "b", "score": 3, "body": "Agreed.", "replies": ""}}]}}}}]}}]
    monkeypatch.setattr(sites.requests, "get", routes({
        "https://www.reddit.com/r/Python/comments/abc123.json": reply(body=listing)}))
    payload = sites.read_reddit("https://old.reddit.com/r/Python/comments/abc123/x/")
    text = payload["text"]
    assert "Free threading!" in text and "a, 50 points: Finally." in text
    assert "  b, 3 points: Agreed." in text


@pytest.mark.parametrize("url, name", [
    ("https://gist.github.com/gaearon/c385a3db3a1823b518f6acc34b7e66ec", "gist"),
    ("https://bitbucket.org/atlassian/atlassian-connect-express", "bitbucket"),
    ("https://rubygems.org/gems/rails", "rubygems"),
    ("https://rubygems.org/gems/rails/versions/7.1.0", "rubygems"),
    ("https://openlibrary.org/works/OL45804W/Fantastic_Mr_Fox", "openlibrary"),
    ("https://www.semanticscholar.org/paper/Attention-is-All-you-Need-Vaswani/"
     "204e3073870fae3d05bcbc2f6a8e263d9b72e776", "semanticscholar"),
    ("https://www.medrxiv.org/content/10.1101/2020.04.14.20065771v1", "biorxiv"),
])
def test_reader_routes(url, name):
    assert sites.reader_for(url)[0] == name


@pytest.mark.parametrize("url", [
    "https://x.com/jack/status/20",          # oEmbed answers 402 Payment Required
    "https://bitbucket.org/account/settings",
    "https://archive.org/search?query=x",
    "https://arxiv.org/abs/1706.03762",      # plain HTTP reads it in 30 ms
])
def test_no_reader_where_none_helps(url):
    assert sites.reader_for(url) is None


# ── block recognition ──────────────────────────────────────────────────────

@pytest.mark.parametrize("page", [
    "About this page Our systems have detected unusual traffic from your computer network.",
    "Verifying your request... Please wait while we verify your session.",
    "Bloomberg Need help? We've detected unusual activity from your computer network",
    "Click the button below to continue shopping Conditions of Use",
    "SORRY Something went wrong on our end. Please go back and try again. eBay Inc.",
])
def test_block_pages_are_recognised(page):
    assert challenges.classify(page)


def test_a_long_article_about_unusual_traffic_is_not_a_block():
    article = ("Google says its systems have detected unusual traffic from your computer "
               "network when bots hammer search. " + "Long article text. " * 200)
    assert challenges.classify(article) == ""


def test_google_block_page_with_long_links_is_recognised():
    # The real page (16 Nov 2026) was 1,395 characters, most of them link targets.
    link = "(https://www.google.com/sorry/index?continue=" + "x" * 400 + ")"
    page = ("**About this page** Our systems have detected unusual traffic from your "
            "computer network. [Why did this happen?]" + link + " This page appears when "
            "Google automatically detects requests coming from your computer network. "
            "[Learn more](https://support.google.com/websearch/answer/86640) " * 3)
    assert len(page) > 1000
    assert challenges.classify(page) == "generic"


def test_script_only_interstitial_is_caught_from_extracted_text(monkeypatch):
    # Scholar's verify page is all script: the HTML check sees nothing, the
    # extracted text is the prompt.
    shell = "<html><body><script>%s</script></body></html>" % ("var a=1;" * 300)
    prompt = "Verifying your request... Please wait while we verify your session."
    for name in ("_tier_direct", "_tier_tls", "_tier_render"):
        monkeypatch.setattr(f, name, tier(html=shell, text=prompt))
    monkeypatch.setattr(extract_module, "extract", lambda html, url=None, **k: {
        "ok": True, "text": prompt, "tier": "trafilatura", "title": "", "published": "",
        "chars": len(prompt)})
    result = f.fetch_and_extract("https://scholar.google.com/scholar?q=x", max_chars=5000)
    assert not result["ok"]
    assert "challenge_detected:generic" in result["reason"]


def test_google_search_failure_carries_advice(monkeypatch):
    blocked = "Our systems have detected unusual traffic from your computer network."
    for name in ("_tier_direct", "_tier_tls", "_tier_render"):
        monkeypatch.setattr(f, name, tier(text=blocked))
    result = f.fetch_and_extract("https://www.google.com/search?q=python", max_chars=5000)
    assert not result["ok"]
    assert any("use the search tool" in w for w in result.get("warnings", []))


def test_thin_google_search_also_carries_advice(monkeypatch):
    stub = ("<html><body><p>If you're having trouble accessing Google Search, please "
            "click here, or send feedback.</p></body></html>")
    for name in ("_tier_direct", "_tier_tls", "_tier_render"):
        monkeypatch.setattr(f, name, tier(html=stub))
    result = f.fetch_and_extract("https://www.google.com/search?q=python", max_chars=5000)
    if result["ok"]:
        assert result["quality"] != "ok"
    assert any("use the search tool" in w for w in result.get("warnings", []))


# ── www twin ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url, family", [
    ("https://reddit.com/r/x", ["reddit.com", "www.reddit.com"]),
    ("https://www.reddit.com/r/x", ["www.reddit.com", "reddit.com"]),
    ("https://localhost:8000/x", ["localhost"]),
    ("https://quotes.toscrape.com/js/", ["quotes.toscrape.com"]),
    ("https://bbc.co.uk/news", ["bbc.co.uk", "www.bbc.co.uk"]),
    ("https://www.bbc.co.uk/news", ["www.bbc.co.uk", "bbc.co.uk"]),
    ("http://192.0.2.10/x", ["192.0.2.10"]),
])
def test_host_family(url, family):
    assert host_family(url) == family

"""What changed in each release, as data: served at GET /v2/changelog (1.11).

The one source for release notes. docs/CHANGELOG.md is generated from it by
scripts/docs_reference.py, and tests/test_changelog.py fails when the package
version has no entry. A client that recorded a version can ask for everything
since (`?since=1.10.1`) and see which changes break it (`breaking: true`)
instead of diffing hashes (Nyx's 1.10.1 review).

Each change: `kind` (added, changed, fixed, removed, deprecated, security),
`area` (the route, field or component), `text`, and `breaking` when a caller
written against the previous release may need to change.
"""

from __future__ import annotations

import re


def _c(kind, area, text, breaking=False):
    return {"kind": kind, "area": area, "text": text, "breaking": breaking}


RELEASES = [
    {"version": "1.11.4", "date": "2026-12-19", "changes": [
        _c("fixed", "fetch",
           "A server that sends a file slowly could hold a read far past its page budget: "
           "the budget was checked only between steps, and a read timeout never fires while "
           "bytes keep arriving. A 1.8 MB PDF sent at about 10 KB/s held one "
           "search-and-fetch for 311 s against its 25 s budget. A direct or TLS download "
           "past the budget now continues only while it is on course to finish within "
           "twice the budget; otherwise it stops with `failure_kind: timeout` "
           "(`download_timeout:` in the attempt). The same PDF stops at 26 s."),
        _c("changed", "search ranking",
           "The local Ettin reranker is off by default (`DETHROTTLED_RERANK=0`; Compose "
           "had `1`). In a blind test on 60 fresh queries it picked the better of results "
           "two and three 13 times against the provider's 11, with 4 ties: no measurable "
           "gain for about 290 MB of memory (evaluations/rerank-shortlist). Set "
           "`DETHROTTLED_RERANK=1` to keep it; `ranking.rerank` in capabilities says "
           "which is in use."),
        _c("added", "dethrottled mcp",
           "The MCP tools over stdio for an MCP client on the same machine "
           "(`uvx dethrottled mcp`): the same code the adapters image serves over "
           "Streamable HTTP, with all 21 tools (`--tools core` for six). Reads ask for "
           "public targets only, as they do remotely. With `--url https://...` and "
           "`DETHROTTLED_TOKEN` it uses a REST gateway and that token's scopes. The MCP "
           "SDK and httpx are now base dependencies."),
        _c("added", "MCP registry",
           "Listed in the official MCP registry as `io.github.halonyx-io/dethrottled` "
           "(`server.json`), published by the release workflow after PyPI."),
        _c("added", "/stats",
           "`usage` (requests, client errors and server errors per route template, and "
           "requests in flight), `models` (whether the reranker and the MiniLM and E5 "
           "corpus models are loaded) and `corpus_indexing` (queue length and whether the "
           "indexer is working). Counts only: no paths, bodies or callers."),
        _c("added", "guided setup",
           "The first question is Light or Full. Light leaves out the reranker, background "
           "corpus indexing, multilingual E5 and Tor: a fresh Light stack idled at about "
           "1.1 GB across its four containers and held about 2 GB after reads "
           "(evaluations/efficiency). The API is the same in both."),
        _c("changed", "layout worker",
           "`DETHROTTLED_LAYOUT_WARM_SECONDS` defaults to 180 (was 600): twelve hours of "
           "live counters showed no warm start and two expired spares."),
        _c("changed", "adapters",
           "The MCP adapter moved from `adapters/mcp_server.py` to "
           "`src/dethrottled/mcp_adapter.py`, so the package and the adapters image ship "
           "one copy. The image is built the same way; a host-managed adapter installs "
           "the new path as `server.py`."),
        _c("added", "documentation",
           "SECURITY.md (reporting and scope), ROADMAP.md and issue templates. The README "
           "gains \"Who this is not for\", \"How it compares\" with a measured five-page "
           "comparison (evaluations/comparison-2026-12) and a stdio MCP setup."),
        _c("fixed", "documentation",
           "Two current guides said 20 MCP tools; there are 21."),
        _c("fixed", "evaluations",
           "Three adapter evaluation scripts loaded a host copy of the access module (from "
           "1.8.0) instead of the checkout's."),
    ]},
    {"version": "1.11.3", "date": "2026-12-18", "changes": [
        _c("fixed", "/v2/status",
           "`workers.layout.metrics` carries the layout worker's warm window: `spare` "
           "(`standby` or `none`), `warm_starts`, `cold_starts`, `spares_expired` and "
           "`warm_seconds`. 1.11.2 added them to the worker, and the API dropped them."),
        _c("fixed", "/v2/status",
           "`workers.browser` names the Compose service (`service: dnb`) and its network "
           "lane (`network_lane: native` or `gate`). The lane was dropped at the API, so "
           "1.11.2's naming fix never reached the status page."),
        _c("fixed", "documentation",
           "1.11.2 documented the capped search chain as `per_source.web` and "
           "`browser_search.status`, which no response has. A capped chain is the `web` "
           "entry in `attempts` (`status: capped`, `capped_after_seconds`) and "
           "`discovery.providers.web.status`."),
        _c("fixed", "documentation",
           "Every setting the code reads is in CONFIGURATION.md: 95 were missing. The "
           "API's own description (OpenAPI) is the current tagline."),
        _c("removed", "settings",
           "`DETHROTTLED_WEB_TIMEOUT`, which nothing used, and the last readers of the "
           "1.8 `DETHROTTLED_CRAWL4AI_*` names (`/v2/status`, the health probe, the "
           "request filter and the Compose budget default). The fetcher has not read "
           "them since 1.9.0, though the guides said it did. Use `DETHROTTLED_RENDER_*` "
           "and `DETHROTTLED_PROBE_RENDER`."),
        _c("added", "release tooling",
           "`scripts/release_audit.py`, run by the tests on every change: versions agree "
           "everywhere; every setting the code reads is documented and every documented "
           "setting is read; `/v2/status` passes on every field the workers report; every "
           "response field the guides name exists in a response recorded from a live "
           "server (`tests/fixtures/wire-shapes.json`, field names only)."),
    ]},
    {"version": "1.11.2", "date": "2026-12-18", "changes": [
        _c("fixed", "/fetch",
           "`wait_for` or a `render_delay` other than the 0.5 s default asks for a rendered "
           "read: under `render: \"auto\"` the renderer goes first, and the cache answers only "
           "with a copy rendered with at least that delay and the same `wait_for`. A page that "
           "read without a browser had ignored both, fresh or cached, with no warning "
           "(Lumina's review). Tuning that still has no effect (`render: \"never\"`, profile "
           "`fast`, a renderer that failed) is named in `warnings` as `render_options_unused`."),
        _c("fixed", "/v2/search",
           "Once another engine has rows, a search waits at most `DETHROTTLED_CHAIN_PATIENCE` "
           "(20 s) for the web chain; past it the rows are returned, the `web` entry in "
           "`attempts` and `discovery.providers.web` say `capped`, and the chain finishes "
           "in the background. With DuckDuckGo, Yahoo and Bing "
           "refusing, a search sat for the onion doors' whole 45 s deadline (47 s, Bert's "
           "review). Profile `thorough`, and a search nothing else answered, still wait."),
        _c("changed", "layout worker",
           "After each conversion the next docling child starts and loads, so a PDF within "
           "`DETHROTTLED_LAYOUT_WARM_SECONDS` (600 s) of the last one skips about 6 s of "
           "imports and model loading: 8.6 s to 2.5 s for one page, measured "
           "(evaluations/layout-prewarm). Each child still converts one document and exits; "
           "a waiting child holds about 620 MB and is stopped when the window ends."),
        _c("fixed", "/fetch",
           "Cookie and consent dialogs drawn by consent-management libraries (OneTrust, Osano, "
           "Fides, Cookiebot, Didomi, Usercentrics, Quantcast, TrustArc and others) are left out "
           "of the text. A rendered read is taken from the whole page, so their wording led the "
           "content and counted towards it: 31% of a Truth Social post and 22% of wired.com, "
           "both reported complete (Lumina's review). A page that was only a consent dialog "
           "now reads as thin."),
        _c("added", "/v2/capabilities",
           "`corpus.retention_days`, how long admitted evidence is kept (Nyx's review)."),
        _c("added", "release tooling",
           "`scripts/bump_version.py` sets the version in every place it is restated, and a "
           "test fails when a compose image default differs from the package version."),
    ]},
    {"version": "1.11.1", "date": "2026-12-01", "changes": [
        _c("changed", "User-Agent",
           "The default is `dethrottled/<version> (automated fetcher)`: no project URL, "
           "organisation or contact. A contact is the operator's to add with "
           "`DETHROTTLED_USER_AGENT`."),
        _c("fixed", "site APIs",
           "Stack Exchange, GitHub, PubMed, npm, Crossref and OpenAlex reads send "
           "`DETHROTTLED_USER_AGENT` like page reads; they had a fixed identity naming the "
           "project's GitHub organisation that the setting never replaced."),
        _c("changed", "REST gateway",
           "`/health` reports `service: dethrottled-rest-gateway`.", breaking=True),
    ]},
    {"version": "1.11.0", "date": "2026-11-27", "changes": [
        _c("added", "failure_kind",
           "`unreachable`: no tier got an HTTP answer because the name does not resolve or "
           "the connection was refused. These reads were `unreadable`, whose sentence claimed "
           "the page had answered.", breaking=True),
        _c("fixed", "failure_kind",
           "A read refused before any request (not a public address, a redirect to one, or "
           "a metadata address) is `policy_blocked` with a sentence saying so, not "
           "`unreadable`. On a public-only read a name that does not resolve is "
           "`unreachable` (`name_not_resolved`), not \"not a public address\"."),
        _c("changed", "REST gateway, MCP",
           "A URL whose name does not resolve is refused as `host does not resolve`, not "
           "`public HTTP(S) URLs required`."),
        _c("security", "/fetch",
           "Link-local (169.254.0.0/16, fe80::/10) and cloud metadata addresses are refused "
           "on every read, every redirect hop included, even on the loopback API that may "
           "read private hosts. `DETHROTTLED_ALLOW_LINK_LOCAL=1` lifts it.", breaking=True),
        _c("changed", "/research",
           "A call without `max_ms` gets the server's default budget, 20 s "
           "(`DETHROTTLED_RESEARCH_MAX_MS`); it had no overall limit. `max_ms: 0` asks for "
           "none. `summary.max_ms_source` says which applied.", breaking=True),
        _c("fixed", "date_source",
           "`page` (or any source) is only claimed with a readable date behind it. Date text "
           "that names no day is reported under `date_hint_rejected` with reason "
           "`unparseable`; it kept the label with an empty `published_at`."),
        _c("added", "search rows",
           "`date_agreement`: how many of the engines that returned the row gave a date, and "
           "how many of those agree with the one shown."),
        _c("changed", "fetch ladder",
           "A 404/410 page whose title or heading says it is a not-found page ends the read "
           "before the browser, even when it is script-heavy (MDN, kubernetes.io, GitHub). "
           "A static 404 from the plain read stands when the TLS read times out or cannot "
           "connect, and a TLS 404 no longer counts as TLS answering first. "
           "GitHub's repository API saying a repository does not exist ends the read too, "
           "and a Stack Exchange id over 2^31-1, which cannot exist, is not asked about."),
        _c("fixed", "render",
           "A render that fails because the host never answered reports that (name not "
           "resolved, refused), not the last unrelated connection the browser's gate "
           "refused. A real 404 is no longer reported as an asset-policy refusal."),
        _c("added", "/v2/changelog",
           "This changelog, as data, with `since` and a `breaking` flag per change."),
        _c("added", "410 responses",
           "Removed routes answer with `Deprecation`, `Sunset` and `Link` "
           "(`successor-version`, `deprecation`) headers, and `deprecated_in` in the body."),
        _c("changed", "dates",
           "Internet Archive first-capture dates stay off by default: measured at the "
           "capped rate, the Archive refused this address after 20 lookups."),
        _c("added", "/v2/capabilities",
           "`request_contracts.sha256`, a digest of the route list, and `dethrottled routes "
           "record|check` to fail a client's start-up when routes it uses have changed."),
    ]},
    {"version": "1.10.1", "date": "2026-11-26", "changes": [
        _c("fixed", "focus",
           "A focus miss no longer adopts a browser copy that matched none of the terms; the "
           "plain read is kept."),
        _c("changed", "fetch ladder",
           "Stack Exchange's API saying a question or answer does not exist ends the read "
           "(`not_found`), instead of up to 15 s behind Cloudflare."),
        _c("fixed", "headed read",
           "A 404 behind a cleared challenge is a failed read with `not_found`, not ok."),
        _c("fixed", "if_changed_from",
           "Says which route's hash it compared (`change_check` warning)."),
    ]},
    {"version": "1.10.0", "date": "2026-11-26", "changes": [
        _c("changed", "focus",
           "Passages come back in document order, with `[…]` between them and the relevance "
           "rank kept as `evidence`."),
        _c("added", "/research", "`max_ms` bounds the whole call; what was not read is "
           "listed under `unread`."),
        _c("added", "/fetch", "`if_changed_from`: an unchanged page answers with no body."),
        _c("added", "/skill", "The agent skill the build ships, with its sha256 in a header, "
           "over the API, the REST gateway and an MCP resource."),
        _c("removed", "/extract, /search-and-extract",
           "Removed after being deprecated aliases since 1.9.5; they answer 410 naming "
           "`/fetch` and `/search-and-fetch`.", breaking=True),
        _c("changed", "fetch ladder", "Static 404s end before the renderer (measured)."),
        _c("added", "/fetch", "`stale` and a `stale_cache` warning on old cached reads; "
                              "product pages cache for 6 hours."),
        _c("added", "search", "`degraded_by` names the engine; a page the caller already "
                              "read dates its search row (`date_source: page`)."),
        _c("added", "/v2/status", "`components.direct_doors`."),
    ]},
    {"version": "1.9.9", "date": "2026-11-26", "changes": [
        _c("added", "MCP", "The version header over MCP."),
        _c("fixed", "search", "`degraded` is honest; `date_engines` on every search."),
        _c("added", "/fetch", "Failed reads carry `failure_kind` and a sentence on what "
                              "it means."),
    ]},
    {"version": "1.9.8", "date": "2026-11-25", "changes": [
        _c("added", "search", "DuckDuckGo's and Brave's onion services over Tor when every "
                              "direct door refuses this address."),
        _c("changed", "search", "Yandex capped; Mwmbl waits."),
        _c("added", "search", "Dates from Bing within the same search, and from a result's "
                              "own URL (1.9.7, released in 1.9.8)."),
    ]},
    {"version": "1.9.6", "date": "2026-11-25", "changes": [
        _c("fixed", "/health", "Readiness is honest; version provenance on reads."),
        _c("added", "content_assessment", "`assessment_scope`."),
        _c("changed", "render", "The render browser is reused."),
    ]},
    {"version": "1.9.5", "date": "2026-11-18", "changes": [
        _c("added", "every surface", "`url` accepted everywhere a URL is."),
        _c("added", "search", "Provider dates from Yahoo; a short date grace on fast."),
        _c("deprecated", "/extract, /search-and-extract",
           "Aliases of `/fetch` and `/search-and-fetch`; removed in 1.10.0."),
    ]},
    {"version": "1.9.4", "date": "2026-11-18", "changes": [
        _c("added", "/fetch", "Accepts `url` as well as `urls`."),
        _c("changed", "search", "One name per engine; Yahoo before Bing."),
    ]},
    {"version": "1.9.3", "date": "2026-11-18", "changes": [
        _c("fixed", "search", "A capped supplement no longer marks a search degraded."),
    ]},
    {"version": "1.9.2", "date": "2026-11-18", "changes": [
        _c("added", "search", "Yahoo beside DuckDuckGo for dates; visible supplements; "
                              "bounded waits."),
        _c("changed", "fetch ladder", "Short pages with no sign of JavaScript-built content "
                                      "are accepted."),
    ]},
    {"version": "1.9.1", "date": "2026-11-18", "changes": [
        _c("added", "search", "Bing's and Yahoo's pages read directly after DuckDuckGo Lite; "
                              "Google last."),
        _c("changed", "/research", "Candidate DNS resolved concurrently; one spare read."),
    ]},
    {"version": "1.9.0", "date": "2026-11-17", "changes": [
        _c("changed", "render", "Chrome replaces Crawl4AI; the render step is `render` "
                                "(was `crawl4ai`).", breaking=True),
        _c("security", "browser", "A kernel-firewalled native browser lane."),
    ]},
]


def _key(version: str) -> tuple:
    return tuple(int(part) for part in re.findall(r"\d+", version)[:3])


def since(version: str = "") -> list[dict]:
    """Releases newer than `version` (all of them when it is empty), newest first."""
    if not version:
        return list(RELEASES)
    floor = _key(version)
    return [release for release in RELEASES if _key(release["version"]) > floor]


def markdown() -> str:
    """docs/CHANGELOG.md, generated by scripts/docs_reference.py."""
    lines = ["# Changelog", "",
             "<!-- Generated from src/dethrottled/changelog.py by scripts/docs_reference.py;"
             " do not edit by hand. -->", "",
             "What changed in each release. The same data is served at `GET /v2/changelog`"
             " (`?since=VERSION` for what changed after a version). **Breaking** marks a"
             " change a caller written against the previous release may need to handle.", ""]
    for release in RELEASES:
        lines += ["## %s (%s)" % (release["version"], release["date"]), ""]
        for change in release["changes"]:
            lines.append("- **%s%s** `%s`: %s" % (
                change["kind"].capitalize(), ", breaking" if change["breaking"] else "",
                change["area"], change["text"]))
        lines.append("")
    return "\n".join(lines)

# Architecture and data flow

<picture>
  <img src="assets/architecture.svg" alt="Local service architecture">
</picture>

Dethrottled separates discovery, reading, browser operation and evidence storage.
The API can run alone with reduced capabilities; full Compose provides the local
browser and renderer paths.

```text
agent / application
  -> local HTTP API, or optional authenticated REST/MCP adapter
       -> discovery: headed DDG/Bing worker, keyless web/news/academic sources
       -> read: direct HTTP -> TLS -> DNB render -> conditional browser recovery
       -> operate: stateful headed browser /drive
       -> parse: local readers, OCR, default format and optional speech workers
       -> retain: versioned documents, source bytes where available, read jobs
       -> retrieve: SQLite cache and normalized public corpus with separate model vectors
```

## Discovery

Known-source text reads add an [observed-gap recovery loop](READ-PLANNER.md) after
the transport ladder. Publisher-declared primary representations and bounded
browser inspection/actions are reassessed before adoption. Trace metadata records
the chosen strategy, reason and result; partial evidence survives failed recovery.

Compose enables a bounded static DDG Lite probe before the headed browser race.
On challenge, poor results or transport failure it falls through to the existing
Patchright worker. The worker races DDG Lite and DDG HTML in separate tabs
with shared pacing, three active searches and bounded waiting. A usable race
winner needs real result URLs and useful text, not just HTTP 200. Direct keyless
DuckDuckGo is the default direct fallback. All DDG acquisition paths share ten
choices, with no automatic pagination; deliberate supplementary sources have
three choices each, six total, and the complete unique menu defaults to and is capped at fifteen.

Normal web/balanced/thorough profiles run the web chain (DDG Lite first; if it refuses or answers thinly, Yahoo's and then Bing's own result pages are read directly (each paced and rested on its own, a decoy page rested like a refusal), then the browser's DDG race, then the same search over Tor (DuckDuckGo's onion, then Brave's, which has its own index) when every door from this server's address has refused, and Google in the real browser only as the last resort) and separate
Yahoo's page (beside DDG, lending dates to DDG's rows; Bing's while Yahoo rests) and Yandex/Mwmbl supplements
concurrently, waiting at most 1 s for supplements (2.5 s for Mwmbl); one novel supplement row follows
every three primary rows. Fast is the web chain plus Yahoo if it answers within 0.3 s, and never
the opt-in neural rerank; thorough adds Bing and waits for every supplement; academic adds specialist sources. News uses RSS and the
configured SearXNG news engines; academic can add Crossref, OpenAlex and arXiv.
Explicit engines can select optional metered providers only when configured.
URL deduplication merges provenance; identical titles alone do not remove
independent URLs. Lexical ranking/fusion and optional stored-corpus candidates
operate before selected sources are fetched. Research can remove near-duplicate
source content after acquisition. Research admits at most 24 unique candidates
across facets, reads ten sources by default (eight of 2,000 characters over MCP), and
allows twenty when requested.

## Acquisition and parsing

The normal ladder is direct HTTP, Chrome-like TLS through curl_cffi, DNB rendering,
then conditional reuse of the headed browser. Rendering restrictions override
automatic escalation. Requested URLs are not forwarded to a hosted-reader service.
Challenges and nearly empty script/iframe shells can reach the headed tier
without a caller knowing its expert flag. A 404/410 from both direct and TLS ends
the read there when the error page is a static "not found", or (1.11) is titled
as one however scripted it is (a static plain 404 is enough when TLS gets no
answer at all); only one that looks like a JavaScript app shell
goes on to rendering (`DETHROTTLED_404_SHELL_RULE`, `DETHROTTLED_404_TITLE_RULE`).
A link-local or cloud-metadata destination is refused before any tier, and at
every redirect hop, on every read (`metadata_target_refused`).
A one-slot fair queue preserves competing reads; caller/exact-host/policy-scoped
sessions retain clearance.

The automatic headed reader inspects after document commitment and polls
interstitials or empty loading documents within a bounded deadline. Ordinary
drive navigation waits for DOMContentLoaded. Partial or clipped snapshots remain
explicitly partial. Navigation/response errors are not converted into useful
content: a headed navigation that answers 404/410 is a failed read
(`headed_target_http_404`), not the site's "page not found" text. That holds after
a challenge clears too: the vendor reloads the page, so the check uses the status
of the document actually read, not the first navigation's. When a site's own API
reader says the question, answer, repository, issue, package, post or item does
not exist (Stack Exchange; GitHub since 1.11; since 1.12 GitLab, Bitbucket,
crates.io, RubyGems, Bluesky, Gists, Open Library and the Internet Archive),
the read ends there as `not_found`
(`not_found_by_site_api` on the skipped tiers): the Stack Exchange API returns
migrated and closed questions, so "not found" means deleted or never existed, and
GitHub's answers 404 exactly when the public repository page does. A Stack
Exchange id over 2^31-1 cannot exist and is not asked about. A reader whose endpoint refuses (401, 403, 429) or cannot be reached rests on
that host for 15 minutes, and the site is read meanwhile as if it had no reader.
Mastodon posts are read through `/api/v1` on whichever host the URL names, so a
404 there is not taken as not found: the host may not run Mastodon. A render that
fails because the host never answered reports why (`target_unreachable:dns`,
`:refused`), not an unrelated connection the browser's gate refused. Cookies are not promoted into the TLS tier or shared between callers.

Reliable byte signatures precede MIME/URL hints for documents. HTML uses the
trafilatura/resiliparse/selectolax cascade. Structured readers preserve page/row
provenance and have a different short-content floor from articles. OCR, captions,
speech recognition and Tika fallback disclose their method and limits.
See [reading and evidence](DEPENDABLE-WORKFLOWS.md).

## Evidence and continuation

The extraction cache, retained documents, retained source bytes and corpus serve
different purposes. A clipped response can reopen a retained document without a
new fetch. Reparse or pixel inspection needs retained source bytes, or a
hash-verified reacquisition; changed bytes are not silently substituted.
Jobs retain committed rows across disconnects and expose explicit resume rules.

Research collects sources, term-matched evidence windows and a coverage ledger.
It does not call a language model or verify an answer. Browser actions are a
separate interaction surface with a durable operation journal; unknown external
mutation outcomes are not automatically replayed.

## Corpus and state

MiniLM and multilingual E5 use separate versioned 384-dimensional indexes and
relevance floors. E5 prefixes queries/passages and fuses retrieval with MiniLM;
FTS5 supports lexical and opaque-identifier lookup. [Corpus v2](CORPUS.md) shares lexical text across models, commits durable
admission before returning reads, and runs inference in a background worker.
The retained v1 path uses its supervised E5 backfill child. Live-web ranking uses
the separate, local Ettin model when available in the Compose deployment.

The API image contains pinned model weights under `/opt/dethrottled/models`.
`/data` holds mutable cache, corpus, documents, source files and jobs. Browser
checkpoints and operation history use the separate `dnb-state` volume.
Optional speech weights have their own persistent volume. Public
adapters share token hashes and admission state outside the raw API.

[Documentation home](README.md) · [Agent guide](AGENT-UPGRADES.md) · [API](API.md) · [Evidence](EVIDENCE.md)


### Discovery observations and local extraction coverage

Search ordering and budgets remain unchanged. The diagnostic search envelope adds
precise outcomes for partial results, genuine empty responses and unavailable or
indeterminate discovery. Readiness observes recent searches without querying
providers. Confirmed correlated DDG refusals share a persisted adaptive rest;
TLS-only failure still permits browser recovery and cached choices remain usable.

Long structured HTML can trigger a selective alternate-extractor comparison when
multiple substantive samples are missing. Comparison occurs before response limits
and retains sampled original evidence. It is a coverage heuristic, not verified
completeness, and does not itself repeat rendering. See [API diagnostics](API.md)
and the [controlled investigation](../evaluations/retrieval-reliability/REPORT.md).

## Outbound domain policy

The [HaGeZi filter](ADBLOCK.md) applies at HTTP/TLS client and managed
browser connection boundaries, including redirects. It does not change ranking,
extraction or corpus retention. A policy-blocked read stops recovery.

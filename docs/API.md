# HTTP API

The default local base URL is `http://127.0.0.1:8787`. It serves the raw,
unauthenticated API plus interactive `/docs` and `/openapi.json`. Public REST
and MCP are optional [adapters](PUBLIC-ACCESS.md) with identity and policy checks.

The [generated HTTP reference](HTTP-REFERENCE.md) lists every documented route,
request field, default and schema constraint from the implementation. Use the
connected installation's OpenAPI/capabilities when versions differ. Unknown
request fields receive 422; cross-field validators impose additional constraints.

## Discover sources

<!-- wire-fields search-envelope: results version outcome degraded degraded_by date_engines date_coverage -->
<!-- wire-fields search-row: url title engines date_source published_at date_hint date_agreement -->
<!-- wire-headers api: X-Dethrottled-Version -->

```sh
curl -sS http://127.0.0.1:8787/v2/search \
  -H 'Content-Type: application/json' \
  -d '{"query":"Python sqlite3 documentation","profile":"web","limit":10,"fresh":true}'
```

`/search` returns an array; `/v2/search` returns a diagnostic envelope including
empty results. First-row telemetry on the array includes attempts/ranking.
The envelope retains legacy `status` (`ok` or `no_results_or_degraded`) for existing
clients. Use additive `outcome` (`results`, `partial_results`, `no_results`,
`unavailable`, `indeterminate`), `degraded` and `discovery.providers` for precise
interpretation. `degraded` and `partial_results` mean an engine asked during this
search failed; an engine skipped because it is resting after an earlier refusal
(`status: resting`) was not asked, so it degrades nothing. Its state stays in
`discovery.providers` and `date_engines`. `no_results` requires successful empty
provider responses; unknown or failed discovery is not silently classified as an
empty web. Partial useful
results keep their original order. Attempts retain acquisition-path failures,
HTTP status, refusal/cooldown diagnostics and provider provenance.
MCP callers select this envelope with `search(diagnostics=true)`; successful
tool execution is distinct from discovery health. The legacy MCP search return
can carry the envelope in a JSON text block rather than `structuredContent`.
`degraded_by` names the engines that failed during this search. Research `queries`
also preserve `outcome`, `degraded` and `degraded_by` per query, including
`indeterminate` for a local search exception, and `deadline` for a query `max_ms`
cut short.
Search defaults to `profile="web"`: the web chain (DDG Lite first; if it refuses or answers thinly, Yahoo's and then Bing's own result pages are read directly (each paced and rested on its own, a decoy page rested like a refusal), then the browser's DDG race, then the same search over Tor (DuckDuckGo's onion, then Brave's, which has its own index) when every door from this server's address has refused, and Google in the real browser only as the last resort) acquires up to ten
primary choices while Yandex (through SearXNG) and Mwmbl (its keyless API) each
contribute up to three.
The normal menu defaults to and is capped at **15 unique URLs**. Duplicate
supplements do not displace primary choices in the candidate menu. Before
reranking, novel Yandex/Mwmbl choices alternate after the primary ones. Partial provider failures leave
healthy sources available; fewer than fifteen results is normal.

`profile="news"` is the exception to primary-first order: dated news engines
(DuckDuckGo News, Google News, Qwant News, Reuters, Bing News) lead, interleaved,
inside the same caps, fresh stories (dated within a week) first, then undated,
then older, with front pages, social posts and headline roundups last and at
most two leading places per site; `ordering` in that metadata counts each,
and undated front and topic pages go last. `engine_order` in the search
metadata shows the order used and any engine demoted for low dated yield.

Search dates come from the engines that show them: DuckDuckGo Lite shows none, so
Yahoo's page runs beside it and lends its dates, and while Yahoo rests after a
refusal, Bing's dated snippets stand in (a decoy page is rejected and rested).
Where no engine shows a date, a full date in the result's own URL
(`/2026/11/13/...`, read with htmldate) is a lead: `date_hint.source` `url`,
`date_source` `url`, never `published_at`. A result the caller has already read
(a retained document in the caller's own namespace: `evidence_namespace`, set by
the adapters to the token's) takes the date that page declares: `date_source`
`page`, `published_at`, and `date_from_document` naming the document. With
`DETHROTTLED_WAYBACK_DATES=1` (off by default), rows still undated ask the
Internet Archive when it first captured them: `date_hint.source`
`archive_first_seen`, `date_source` `archive`, never `published_at` (the page
existed by then; it is a bound, not the date). Lookups are capped at 20 a minute
and wait at most 0.5 s per search; later answers serve the next search.
`date_engines` in the search metadata, on every profile, reports each one's
`status` (`ok`, `resting` with `retry_in_seconds`, `decoy`, `capped`, or
`not_requested` where the profile does not ask them, as `news`, whose dates come
from news feeds), so undated rows can be told apart from an absent date source.

Every response carries an `X-Dethrottled-Version` header naming the API build
that served it: from the API itself, forwarded by the REST gateway, and set by
the MCP adapter and by the gateway on their own responses (MCP traffic,
`/health`, errors), which also carry `X-Dethrottled-Adapter-Version`. The
`/v2/search` and
`/research` envelopes a `version` field. Every fetched row carries
`produced_by_version`: the serving build for a fresh read, the recorded one for a
cached read, `unrecorded` when an older build cached it. A cached copy over three
days old (`DETHROTTLED_STALE_CACHE_SECONDS`), or one marked `unrecorded`, carries
`stale: true` and a `stale_cache` warning; every fetched row carries `stale`. Shop
product pages (a `Product` declaration or a shop URL such as `/ip/`, `/dp/`,
`/products/`) are cached for six hours, not the 21 days articles get, and older
copies expire by that rule too. A cached assessment from
before `assessment_scope` existed is labelled from its `pollution` value. A rendered
read's attempt records `render_browser` (`browser_reused`, `browser_age_seconds`,
`context_reused`, and `phases`: `navigate_ms`, `wait_for_ms`, `settle_ms` with its
`settle_outcome`, and `scroll_ms`), on a failed render too, and a failed headed attempt records
its `browser_recovery` (challenge and loading polls, ready state, navigation). `/v2/search` accepts `diagnostics` as a no-op, so MCP-style
calls work; other unknown fields are still rejected.

Search rows carry additive `source_type`, `fetch_relevance`, `snippet_tokens`,
`date_source` (`structured`, `page`, `snippet`, `url`, `archive`, `none`), `published_age_days`,
`engines_consensus` and `consensus_score`. `engines` lists every provider that
found the URL, the kept row's engine first.
A row from Google (the last-resort route) carries `destination`: `method` is
`redirect` (Google's own 302) or `direct`, or `cross_engine_match` with
`inferred: true` and `matched_from` when the URL was matched from another
engine's row on the same domain and title. Google throttles its opaque `/goto`
links per results page, so resolution stops at the first throttle page; results
still without a URL are listed, not dropped and not guessed, in `unresolved`
(`rank`, `title`, `snippet`, `domain`, `engine`, `reason`) in the search metadata.
Use `published_at` for a parseable provider-reported calendar date. `date_hint`
separately labels provider or snippet text. A relative snippet date ("3 days
ago") is resolved when the result is captured: the hint keeps the original text
as `value` and adds `resolved`, `precision` and `observed_at`. Both are
unverified. Fetch the source when the publication date is material.
A date more than a day in the future, date text that names no calendar day
(`reason: unparseable`), or a snippet date that contradicts a provider date for
the same page, is reported under `date_hint_rejected` instead of being used; a
row never claims a `date_source` without a readable date behind it.
`date_agreement` counts the engines that returned the row (`engines_returned`),
those that gave it a date (`engines_with_date`) and how many of those agree with
the date shown, within a day (`agreeing`, `engines`). Dates read from the URL or
the Archive are not engine votes. `1 of 1` means a single engine's word; it is
`null` when the row shows no date.
`/v2/search`, and the first row of `/search`, also expose `dated_results`,
`date_coverage` (`provider`, `page`, `snippet`, `none`, `rejected` counts for the
returned rows), `deduplication`, `freshness_note` and `decoy_buckets`. A snippet
date is a lead, not a verified publication date.

One page reached under several addresses (scheme, `www`/`m`/`amp` host,
tracking parameters, index page, query order) is one result. The first copy
keeps its place and absorbs what the others carried: a missing date or snippet
and their provenance. A copy at a different address is listed under the row's
`duplicates` (`url`, `provider`, `reason`); `deduplication` counts the merges. A decoy bucket is dropped only when another provider proves the
query can be echoed.

`profile="fast"` is one round of requests: the web chain, plus Yahoo's page if it
answers within `DETHROTTLED_FAST_GRACE` (0.3 s) of the chain, and no neural rerank. `web` (the
default; `balanced` is the same) adds Yahoo's page beside DDG, whose copies of the
same URLs lend DDG's rows their dates, and the Yandex and Mwmbl supplements, waited
for at most `DETHROTTLED_SUPPLEMENT_WAIT` (1 s; Mwmbl `DETHROTTLED_MWMBL_WAIT`, 2.5 s). `thorough` also reads Bing's page and
waits for every supplement. One supplement row follows every three primary rows, so
they are visible at small limits. Explicit news and academic profiles retain their
specialist sources. `engines="web"` deliberately requests only the primary route;
`engines="web,yahoo,yandex,mwmbl"` explicitly requests the default combination;
`bing` and `yahoo` name those direct doors as supplements.
`categories="news"` and `language` remain supported controls. Unknown fields and
requests above fifteen are rejected. Existing cached provider rows obey the caps.

SearXNG supplements use separate explicit engine calls and one first page, with
`language="all"` when no language is supplied. Their SERPs may contain more rows,
but Dethrottled admits at most three per engine. No search pagination or article
fetching is triggered just to fill a menu. DDG acquisition alternatives count as
one provider family. Provenance records supplementary engine, original rank and
page before URL deduplication. Bing/Brave/Google are not automatic web supplements.

Provider order is the baseline. `rank=true`/`ranking="bm25"` selects lexical ranking;
`ranking="fusion"` combines source and lexical order. `prefer_domains`, `recency`
and stored `corpus` candidates are explicit refinements. Neural `rerank=true`
is rejected as a request flag. The local Ettin reranker is an opt-in (`DETHROTTLED_RERANK=1`).
Check `ranking.rerank` in capabilities and `neural_score` and the ranking trace
in search responses. Provider ordering remains available on model failure.
Optional keyed engines require explicit selection.
The [ranking evaluation](../evaluations/search-policy/results/2026-11-03/REPORT.md)
records the earlier comparison of lexical and fusion policies.

Research uses up to fifteen choices per query and interleaves facets into a
**24-URL global candidate pool**. `max_sources` defaults to ten and allows up to
twenty. It selects at most `max_sources + 4` primary URLs (never above 24), using
replacement candidates only when reads fail or duplicate earlier content.
This ceiling concerns selected primary URLs; automatic transport recovery and
optional attachment reading can make additional acquisition attempts. Known-URL
fetching and retained-document text limits are separate from discovery menus.

## Read known URLs

```sh
curl -sS http://127.0.0.1:8787/fetch \
  -H 'Content-Type: application/json' \
  -d '{"urls":["https://docs.python.org/3/library/sqlite3.html"],"focus":"in-memory database","max_chars":8000}'
```

`/fetch` reads one to ten URLs.
`format` is `text`, `links` or `html`; `/extract-with-links` retains links. REST
accepts legacy `raw`/`links` booleans; MCP uses canonical `format`. `focus`
requires text format. With `focus`, up to four matching passages are chosen by
relevance and returned whole (each starts and ends at a sentence or word
boundary) in document order, with `[…]` wherever text was left out, before,
between or after them; `evidence` gives
each passage's `offset` in the full extraction and its relevance `rank`.

`if_changed_from` takes the `document_sha256` of an earlier read of the same URL.
The page is then read live (never from cache). An unchanged page returns
`unchanged: true` with no content; a changed one returns in full with
`unchanged: false`; a failed read returns `unchanged: null`. The hash is of the
extracted text, so pass the hash of a plain read (no `focus`, `selectors` or
`render`): those can take another route (the browser instead of the plain read) and
hash differently even when the page has not changed. A changed answer carries a
`change_check:` warning naming the tier it compared.

`render=auto|always|never` controls rendering; legacy booleans map true to
always and false to auto. `always` prioritizes browser rendering; `never` and read profile
`fast` prohibit rendering. Fetch profile defaults to balanced; thorough also
requests headed fallback. Challenges and script-only shells can trigger headed
recovery automatically. `headed_fallback=true` additionally requests it for other
failures. A 404/410 from both the plain and the TLS read ends the read there when
the error page is a static "not found", or (1.11) when its title or first heading
says it is a not-found page, however many scripts it carries; a static 404 from
the plain read stands on its own when the TLS read gets no answer at all (timed
out or could not connect); one that looks like
a JavaScript app shell (scripts, almost no text, the app's own title) still goes
to the renderer (`DETHROTTLED_404_SHELL_RULE=0` restores the old ladder,
`DETHROTTLED_404_TITLE_RULE=0` the 1.10 rule; measured in
`evaluations/not-found-rule`). `render=never` is the fast path for link checking.
Link-local addresses (169.254.0.0/16, fe80::/10) and cloud metadata services are
never read, on any tier or redirect hop, even by the loopback API, which may read
private hosts (`failure_kind: policy_blocked`, `failure_reason:
metadata_target_refused`; `DETHROTTLED_ALLOW_LINK_LOCAL=1` lifts it).
A 404/410 seen by the headed browser is a failed read, never content. `wait_for` is a CSS readiness selector; `render_delay` is the least
time the renderer waits after the page loads; the wait for network quiet or
stable text runs within it, not after it (since 1.12.0). It is not a guarantee
of complete dynamic content. Setting either
(a `render_delay` other than the 0.5 s default) asks for a rendered read: under
`render: "auto"` the renderer goes first, as with `"always"`, and the cache answers
only with a copy rendered with at least that delay and the same `wait_for`. When
the tuning still had no effect (`render: "never"`, profile `fast`, or a renderer
that failed so the read came from a cheaper tier) the row says so in `warnings`
(`render_options_unused: ...`).

`fresh=true` refreshes/replaces cache entries. `cache_mode=use|refresh|bypass`
and `max_age` provide finer control; bypass neither reads nor writes.
`recovery=manual` disables the higher-level navigation/asset recovery layer,
not the underlying transport ladder. Explicit render and OCR restrictions remain
in force. See [reading and evidence](DEPENDABLE-WORKFLOWS.md) for file ranges,
OCR, captions, speech, retained text and source inspection.

## Interpret a read

<!-- wire-fields fetch: url quality tier cached content produced_by_version retrieved_at cache_age_seconds stale warnings content_assessment acquisition browser_recovery document_sha256 date_basis -->
<!-- wire-fields fetch-failed: url quality failure_reason failure_kind warnings acquisition acquisition_attempts browser_recovery render_browser content_assessment -->

Ordinary text reads use the [autonomous read planner](READ-PLANNER.md) after initial
acquisition. `read_plan.decisions` records the selected strategies, triggers, timings
and adoption outcomes. `read_plan.stop_reason` explains why recovery stopped; it does
not verify an answer. Retain `acquisition_url` and publisher-alternative provenance.

| Field | Meaning |
|---|---|
| `quality` | `ok`: extracted; `thin`: short HTML with uncertain coverage; `suspect`: possible error-banner pollution retained after recovery; `failed`: no useful read |
| `tier` | Acquisition/extractor path, such as `headed/trafilatura` |
| `failure_reason`, `acquisition_attempts` | Actual failures and attempted tiers; a cache hit is not an invented acquisition |
| `failure_kind` (failed reads) | `not_found` (HTTP 404/410 on every tier asked, a real browser included when the renderer ran; or a real browser got past the site's check and then got 404/410, or the site's own API says the page does not exist), `blocked` (the site refused automated access), `timeout`, `unreachable` (1.11: no tier got an HTTP answer because the name does not resolve or the connection was refused), `renderer_unavailable` (our renderer was busy or down), `policy_blocked` (our own filter or network policy, including a target refused before any request: not a public address on a public-only read, a redirect to one, or a link-local or metadata address) or `unreadable` (pages answered, no readable text). The first `warnings` entry says the same in a sentence. A failed read carries `acquisition`, `browser_recovery`, `render_browser` (the last render's, or `null`) and `content_assessment.assessment_scope: no_content`, like a successful one |
| `warnings`, `extraction`, `source_partial` | Parser/OCR/layout limits and incomplete source coverage |
| `truncated`, `content_chars`, continuation | Response/source bounds; inspect alongside extraction metadata |
| `document_id`, `document_sha256` | Scoped retained version for continuation and citations |
| `workflow.next_actions` | Relevant follow-ups with exact tool names and arguments |
| `browser_recovery` | Queue/poll timing, ready state, checkpoint restoration and initial navigation |
| `content_assessment` | Non-destructive error-banner and gate-page signals, exact full-extraction spans and text hash; not an answer verifier |
| `source_type`, `page_type` | URL-shape source class and extraction shape (article/list/document/unreadable) |
| `date_source`, `date_basis`, `published_age_days` | `page` when the page gives a readable date, otherwise `none`; `date_basis` says how: `declared` (meta tags, JSON-LD, microdata, a `<time>` element or the site's API), `inferred` (the extractor read it from the page's text, which can mistake a cited date for the page's own) or `none`; and its age. A future date, date text that names no day (`unparseable`), or an extractor's guess whose year appears nowhere in the page, is reported under `date_hint_rejected` |
| `page_metadata.published`, `page_metadata.modified` | Publisher-declared publication and modification dates, as written |
| `tokens_estimated` | Character-based approximate LLM token cost, not a tokenizer count |
| `gate_page:*` warning | Login, paywall, access-denied or maintenance wall; content may be partial even when long. `paywall` also covers a teaser: a page whose schema.org data says `isAccessibleForFree: false`, read in under 200 words or under half its declared `wordCount`. A gated row has `quality: thin`, `content_status: gated` and `workflow.state: access_gate`, with no follow-ups: a rendered or headed read shows the same wall. Research skips it with reason `gated` |

Batch reads keep input URL order and at most four active reads per request;
completed slots are refilled while slower reads continue. Link-format output
resolves relative anchors against the final acquired URL after redirects.

Malformed or incompatible cached search/extraction records fall through to
normal acquisition instead of becoming evidence. Valid cached empty search lists
remain hits; the cache lifetimes and request freshness controls still apply.

HTTP 200 does not mean every URL succeeded. Extraction success does not verify
the answer or complete source coverage. `response_format="concise"` reduces
duplicate representations, including full-document PDF text-layer blocks and
timed caption cues that would otherwise bypass the excerpt limit (it keeps the
text and `start_seconds` of the cues of the returned text, so a quote keeps its
timestamp, and counts the rest in `extraction.presentation.omitted_segments`), and page `assets` (kept, up to five,
only when `content_status` is `image_content`; `assets_total` counts them). Page numbers, methods, text counts,
warnings, retained-document handles and continuation remain. REST defaults to
`detailed`; MCP fetch, research, document and job reads default to `concise`, and MCP
research reads eight sources of 2,000 characters by default (REST: ten of 12,000).
For the same reason MCP `fetch` without `max_chars` gives two or more URLs a shared
20,000 characters (ten get 2,000 each), and `fetch_job` reads return three sources a
call unless `limit` says more. At these defaults a concise MCP response stays under
about 40,000 characters; Claude Code moves a tool result over about 45,000 out of
the model's view (`evaluations/mcp-output-size`). Concise rows also collapse routine
metadata to its outcome: `read_plan` to its `stop_reason` when no recovery ran,
`workflow` to its `state` on a plain success with no follow-ups, `content_assessment` to its
verdict unless something was flagged, `acquisition` to what differs from a plain read;
they leave out `corpus_indexing`, `page_metadata`, a search `snippet` beside page text
and a plain 200 `origin_response`, and PDF pages state `layout_coordinate_space` and
`layout_may_be_incomplete` once on `extraction` instead of on every page. Request
`detailed` explicitly when you need block text and coordinates. Concise mode does
not shorten the canonical retained document or certify completeness. For detailed
layout from a long PDF, reparse a small explicit page range rather than requesting
all page blocks at once. Detailed fetch, retained-read, job and research source
responses add `large_detailed_response` to `warnings` when known text
representations total at least 131,072 characters. This is a conservative
lower bound, not an exact JSON-size measurement; other metadata can also be
large. The warning recommends `response_format=concise` and `max_chars`; it
does not discard detailed fields or alter retained evidence.

`content_assessment.pollution` is `suspected`, `none_detected` or `not_assessed`.
Structured documents are not classified as website UI. A narrow set of leading
error instructions and small source HTML alert containers can flag mixed content;
quoted/code examples are excluded where identifiable. Unknown phrases and languages
can be missed. `none_detected` does not certify clean text. `assessment_scope` says
what was checked: `html_text`, `no_content` on a failed read, or
`structured_document_not_assessed` for PDF, Office and data documents, whose `inspected_chars` of 0 means "not checked", not "clean"
(their extraction quality is in `extraction`: page methods, text-layer counts and
layout limits). `usable_content` is `unverified` on every read by design
(`none` on a failed one): dethrottled never claims a read answers anything. Completeness is `unknown`, or `suspected_incomplete`
when multiple substantive structural samples remain absent. Neither is a
completeness proof.

For long structured HTML, `extraction.completeness` records whether structural
sampling ran, how many anchors were sampled/missed, which extractors were compared,
and whether selection changed. Missing samples selectively trigger alternate
extraction before response clipping; normal successful pages do not run every
extractor. An alternate must retain every previously matched sample and add coverage.
Known furniture is excluded; ambiguous or unstructured material can remain missed.
Warnings and canonical-text offsets remain available. This does not automatically
repeat browser actions: a local extraction gap is not evidence that rendering again
will help. `workflow.state=needs_inspection` surfaces unresolved suspected gaps.

Each span supplies `start`, `end`, `quote`, `kind`, `signal` and
`offset_in="full_extraction"`. Positions are Unicode character offsets in the full
retained extraction identified by `text_sha256`, before focus, clipping or HTML/link
output transforms. They may lie outside the returned excerpt. Use the retained
document to inspect the range. `unflagged_chars` counts characters outside suspect
spans; it does not measure usable evidence.

Suspect HTML automatically continues through available acquisition tiers, including
the headed browser when allowed and within budget. A substantial clean extraction
is preferred; if recovery fails, the mixed text is retained with `quality="suspect"`,
warnings and `workflow.state="needs_inspection"`. Short clean fragments do not silently
replace a richer mixed result. `render="never"` and the fast profile prevent rendering.
Cache hits retain diagnostics without pretending to attempt fresh recovery; old cached
text is assessed on read, with HTML-only signals unavailable if no HTML was retained.
Non-cache acquisition attempts include `elapsed_ms` and extraction assessment summaries
when text was produced. An attempted browser tier is not proof of successful navigation.

`research` returns suspect reads under `partial_sources`, preserving their content,
warnings and document references while seeking clean `sources`. These partial reads
are not silently indexed into the corpus or counted as clean evidence.

## Combine discovery and evidence

<!-- wire-fields research: version question queries sources summary -->
<!-- wire-fields research-summary: elapsed_ms max_ms max_ms_source stopped -->

`POST /search-and-fetch` ranks/selects before
reading and returns search metadata with each extraction outcome. OCR controls
are explicit; it is not a general prohibition on OCR in combined reads.

```sh
curl -sS http://127.0.0.1:8787/research \
  -H 'Content-Type: application/json' \
  -d '{"question":"How does Python sqlite3 create an in-memory database?","max_sources":4}'
```

Research defaults to web-only discovery. Supply up to ten facet queries in
addition to the question. It returns source IDs, evidence windows, query
attempts, skipped sources and `coverage.facets`. A read that is the same page
as an accepted source (same address, or a same-site declared canonical) or has
the same or nearly the same text is skipped as `duplicate_content` with
`duplicate_of` and `duplicate_reason` (`same_url`, `same_text`, `near_text`);
the kept source lists it under `duplicates`, and `summary.deduplication` counts
them. Texts under 80 words are never treated as copies. Term matches are not semantic
verification; no model writes the answer. Two research requests can run at once;
excess work returns a typed 429 with a retry hint. `max_ms` (1,000 to 600,000)
bounds the whole call: when it runs out, research starts no new searches or reads,
returns what it has read, lists the rest under `unread` (`reason: time_budget`),
and sets `summary.stopped` to `time_budget`. Without it the server's default
budget applies, 20 s unless the operator set `DETHROTTLED_RESEARCH_MAX_MS` (1.11;
before, there was no overall limit and an uncapped call was measured at 48 s);
`max_ms: 0` asks for no overall limit, each read still bounded.
`summary.max_ms` is the budget that applied (`null` for none) and
`summary.max_ms_source` is `default` or `caller`.

## Continue, inspect or operate

| Need | Routes |
|---|---|
| Retained text/focus or reparse | `POST /documents/read` |
| Exact blocks/citations/structure | `POST /documents/structure` |
| Supported source pixels | `POST /documents/image` |
| Bounded site traversal | `POST /site/crawl` |
| Programmatic resolve and bulk exports | [DPR](DPR.md), `POST /v1/dpr/jobs`, `POST /v1/dpr/resolve` |
| Retained metadata and version comparison | `POST /documents/status` or MCP `document` (`action="status"`) |
| Durable read batches | `POST /jobs/fetch`, `/jobs/read`, `/jobs/resume`, `/jobs/cancel` |
| Browser interaction, downloads and app data | `POST /drive` |
| Stored semantic/lexical/hybrid retrieval | `GET /corpus/search`, `/corpus/stats` |

[Browser operation](DRIVE.md) explains actions, state and replay. Public adapters
force caller namespaces and public-target policy; callers cannot impersonate
another identity with raw internal `evidence_namespace`/`public_only` fields.
When browser events are included, `events.network_policy_blocks` reports
navigation-policy refusals with hostnames and reasons.

<!-- wire-fields drive-events: network_policy_blocks -->

## Diagnose the installation

<!-- wire-fields status-components: service primary_discovery tor_search direct_doors -->
<!-- wire-fields capabilities-contract: workflow_sha256 skill_sha256 -->

`/health` proves liveness. `/ready` reports recent real-search observations,
separating primary discovery from supplements/news. Status reads issue **no upstream
search probes**. Until the first search after start-up, `status` is `initializing`
(no evidence yet, not an outage). An engine's last real observation stands however
old it is, with `age_seconds` and an `observation_state` of `current` (under 60 s),
`stale` (under 30 minutes) or `old`; a cache hit neither refreshes nor erases it.
Only an engine seen failing makes `status` `degraded`. Component statuses in
`/v2/status` use one vocabulary: `ok`, `degraded`, `down`, `unobserved` or
`not_configured`. Successful cached results do not establish fresh upstream
availability.
`components.direct_doors` lists Yahoo and Bing (the date sources) and Mwmbl with
`resting`, `retry_in_seconds` and their last real outcome, so a caller can tell
before searching that dates will be thin; it never changes the overall `status`.
`GET /skill` returns the agent skill this build ships (`text/markdown`, sha256 in
`X-Dethrottled-Skill-Sha256` and `client_contract.skill_sha256` in
`/v2/capabilities`); the REST gateway serves it too, and MCP as the resource
`dethrottled://skill`.
`components.tor_search` describes the Tor search door (see
[operations](OPERATIONS.md#tor-search-door)): `not_configured` when switched off,
`down` when Tor is unreachable, `degraded` while Tor connects or both onion
providers are resting, with Tor's bootstrap progress and uptime, the cooldown and counts since
start-up. It never changes the overall `status`.
Use one normal search to obtain current evidence, rather than polling readiness.
`ddg_family` distinguishes active cooldown from recovery due; timer expiry does not
establish recovery. Worker liveness is reported separately;
`/v2/status` probes configured workers and backfill; `/v2/capabilities` publishes
formats, providers and the agent contract. `/stats` includes cache/tier health,
renderer and headed admission, waymark and engine-policy counts. Domain names in
`domain_health` are shown only to the local operator; adapter callers get counts.
Since 1.11.4 it also reports `usage` (requests in flight, and per route template
the requests, `client_errors` and `server_errors` since start-up; never concrete
paths, bodies or callers), `models` (whether the reranker and the MiniLM and E5
embedding models are loaded in this process; reading it loads nothing) and
`corpus_indexing` (pending and running index jobs and whether the indexer is
alive, or `started: false` before the corpus is first used). Indexing runs in
the background after reads, so CPU use can continue for a while after a
response; `corpus_indexing` shows it. No single green health route proves web coverage.
<!-- wire-fields stats: usage models corpus_indexing version uptime_seconds cache tiers -->
Record request IDs, exact controls, timing and returned warnings for a failed task.

[Documentation home](README.md) · [Agent guide](AGENT-UPGRADES.md) · [API](API.md) · [Evidence](EVIDENCE.md)

[Corpus v2](CORPUS.md) adds public-admission reports,
coverage/provenance, explicit `mode=hybrid`, domain filtering, and durable-job
status. `support=standard` checks model/source agreement or query terms;
`support=broad` includes warned single-model candidates when more coverage is
needed. Neither verifies that an answer is present. Existing response envelopes
and the ten-result limit remain.

## Outbound domain-filter diagnostics

The [native adblock layer](ADBLOCK.md) adds `adblock` state to capabilities,
status and stats. Refused fetches retain `quality=failed`, add
`policy_blocked=adblock` and an `adblock_blocked:` failure reason. Their workflow
has `state=policy_blocked` with no retry actions. This is distinct from an upstream
network failure. No new request arguments or endpoints are required.

## Corpus diagnostics

`GET /corpus/stats` is the canonical stats route; `v2` describes the corpus schema,
not a `/v2/corpus` HTTP namespace. Capabilities advertise `corpus.endpoints`.
For schema 2 the stats envelope adds `lifetimes`: search/extraction cache default
TTLs, actual document TTL/size policy, configured corpus days and independent-clock
semantics. Existing `models`/`index` fields and schema-1 responses are preserved.
See [lifetime diagnostics](CORPUS.md#lifetimes-are-independent).

## Corpus discovery and candidate diagnostics

`GET /v2/capabilities` exposes `corpus.requests.search` and `.stats` alongside the
unchanged `corpus.endpoints`, and `corpus.retention_days`, how long admitted evidence
is kept (`DETHROTTLED_CORPUS_RETENTION_DAYS`, 90 by default; `/corpus/stats` reports
the same figure as `lifetimes.corpus_retention_days`). Search requires the REST query parameter `q`, for
example `GET /corpus/search?q=land%20patent&mode=lexical`; MCP names it `query`.
The search envelope reports `result_kind=retrieval_candidates`, a `support_note`
and `answer_support=unverified`. Schema-2 hits add bounded `query_anchors` literal
overlap diagnostics. Neither counts, overlap nor model agreement verify answers.
See [corpus semantics](CORPUS.md#candidates-are-not-answer-coverage).

## Request discovery, crawl outcomes and progressive jobs

`/v2/capabilities.request_contracts` is generated from OpenAPI and describes
methods, required/accepted body fields and query names; its `sha256` changes
whenever any of that does. `dethrottled routes record --file routes.json` saves
the routes a client uses (`--only "POST /fetch"`, repeatable) and `dethrottled
routes check --file routes.json` exits 1, naming each change, when one is gone,
lost a field or now requires one: run it at start-up to fail loudly instead of
mid-task. `GET /v2/changelog` lists what changed in each release, newest first,
with `kind`, `area`, `text` and `breaking` per change; `?since=1.10.1` keeps the
later releases and `breaking` collects the breaking changes among them. The
generated [changelog](CHANGELOG.md) has the same entries. It complements the
corpus-specific example without duplicating a hand-maintained parameter list.
REST names differ deliberately: `question` for research, `query` for search, `q`
for corpus lookup, `urls` for fetch/crawl/job submission, `document_id` for retained
reads and `job_id` for job polling. Use `limit`, not an invented `maxResults`.

`/site/crawl` identifies `operation=site_crawl` and reports `outcome=pages_read`,
`partial` or `no_ok_pages`, alongside the existing `sources`, coverage ledger and
continuation URLs. `no_ok_pages` means no attempted source was rated `quality=ok`;
it does not erase thin/suspect evidence. Short navigation pages can still supply
bounded same-origin links. Per-source warnings and policy refusals are retained.
The legacy `coverage.failed` count includes every non-`ok` row. HTTP 200 means the
bounded traversal ran, not that pages were acquired or an answer was verified.

The same distinction applies to batch fetches and jobs. Inspect each URL's
quality/failure diagnostics. Job `completed` counts finished positions, including
failed reads; a running 1/2 job may legitimately await its second URL. Poll using
`next_cursor`/`poll_after_ms` and preserve each returned source's outcome.

## Constrain source choices

`/search`, `/v2/search`, `/search-and-fetch` and `/research` accept `domains` and
`exclude_domains` (up to 20 hostnames each). Includes match the exact hostname and
its subdomains; exclusions win. Use hostnames, not URLs, ports or wildcards.
Internationalized hostnames are normalized to IDNA. Includes intersect existing
`site:` operators; they do not broaden them. `prefer_domains` remains a ranking
preference and is not a filter.

```sh
curl -sS http://127.0.0.1:8787/v2/search \
  -H 'Content-Type: application/json' \
  -d '{"query":"climate observations","domains":["nasa.gov","noaa.gov"],"exclude_domains":["blogs.nasa.gov"],"limit":10}'
```

Constraints rewrite the provider query and validate candidate hostnames before
provider/menu caps, including corpus additions. Filtering scans the already acquired
first page; it adds no automatic searches or pagination. Providers may ignore query
operators, so fewer matching sources is normal. Diagnostics preserve provider
failures and add `constraint_outcome=no_matching_candidates` if no eligible sources
survive. This does not prove that the wider web has no matching sources. Mutually
exclusive constraints return `outcome=constraints_unsatisfiable` without an upstream
request. Use the diagnostic envelope to inspect empty responses.

## Extract named HTML fields

`/fetch` accepts `selectors`, a dictionary of named CSS
field specifications. This is deterministic text/attribute extraction, not JSON
Schema inference or an LLM. It works for non-agent applications too.

```sh
curl -sS http://127.0.0.1:8787/fetch \
  -H 'Content-Type: application/json' \
  -d '{"urls":["https://example.org"],"response_format":"concise","selectors":{"title":{"selector":"title"},"destinations":{"selector":"a[href]","attribute":"href","all":true,"required":false,"max_matches":10}}}'
```

Each specification has `selector`, optional `attribute` (otherwise text), `all`
(default false), `required` (default true), `max_matches` (20, at most 100), and
`max_chars` (2,000, at most 10,000 per value). Up to 32 fields and 64,000 total value
characters are returned. Attribute values are literal source values: relative links
remain relative. Selectors run on acquired HTML, independently of the prose excerpt;
requesting them bypasses the prose-only extraction cache because it contains no HTML.
The usual acquisition and recovery policy still applies. Recovered non-HTML evidence
may have no eligible HTML; no second request is invented to satisfy the fields.
Small acquired HTML documents remain eligible for selectors even when there is
too little prose for the article extractors. Selector success does not upgrade
short prose to `quality=ok`; clipped HTML retains its partial-source flag.

Results add `structured`, `structured_status` and `structured_provenance` (selectors,
match counts, acquired HTML hash, source URL and retained document handle when present).
Missing required fields do not change `quality`; their values are null or empty lists.
Check `satisfied`, `missing`, `reason` and `truncated_fields` independently of transport
and prose quality. HTML selectors are not canonical prose offsets. Invalid selector
syntax or malformed specifications receive 422 before acquisition; unsupported
`schema` inference is rejected. Fetch jobs accept the same specifications.

## Map candidates before reading a site

`POST /site/crawl` and MCP `crawl_site` accept `mode="map"`; omitted mode preserves
existing crawling. `max_pages` limits the returned URL menu (default 10, maximum 50).
`max_discovery_requests` separately limits seed/nested-sitemap acquisitions (default
5, maximum 20); `max_depth` bounds nested sitemap traversal. Mapping reads supplied
HTML seeds and sitemap indexes/urlsets, but does not recursively fetch each linked
HTML candidate or automatically guess sitemap locations. Supply a known sitemap as
a seed when useful. Same-origin/path-prefix scope and public-target policy remain.

```sh
curl -sS http://127.0.0.1:8787/site/crawl \
  -H 'Content-Type: application/json' \
  -d '{"urls":["https://example.org/sitemap.xml"],"mode":"map","max_pages":10,"max_discovery_requests":3,"render":"never"}'
```

Map sources are URL candidates, without evidence quality or document IDs. No corpus
indexing or retained evidence is created. `coverage.attempted=0` counts evidence
reads, **not network requests**: inspect `discovery_requests`, `discovery_attempts`,
failures, truncation, frontier and limits. Acquisition may still use more than one
tier per discovery URL. The existing ladder/parser is reused; this is not a new
zero-cost HTML transport. Follow selected candidates with fetch. Sitemap exhaustion
never establishes whole-site completeness.

Field status also reports `source_html_partial` when the acquired DOM/HTML was
clipped; filled fields do not establish completeness. When browser recovery adopts
a new DOM, selectors use that adopted capture rather than stale initial HTML.

Malformed URL and explicit network-policy refusals stop further automatic attempts;
`policy_blocked=network` distinguishes the latter from an upstream outage. Their
workflow gives no transport retry. Ordinary connection/DNS failures retain bounded
recovery rather than being declared permanent after an arbitrary short timeout.

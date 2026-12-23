# Using Dethrottled from an agent

Dethrottled returns source choices, readable evidence and browser operations.
It does not supply a language-model answer or verify a proposition. This guide
helps select a tool and its controls; exact fields, bounds and defaults belong
in the generated [HTTP](HTTP-REFERENCE.md) and [MCP](MCP-REFERENCE.md) references.
Check the connected installation before relying on an optional worker.

## First connection

For MCP, initialize and retrieve `tools/list`. Forward initialization instructions,
full tool schemas, structured results and native image blocks to the agent.
For HTTP, inspect `/v2/capabilities` and `/v2/status`. Compare API and adapter
application versions; the MCP SDK version is a separate dependency. Compare the
initialization workflow hash with `client_contract.workflow_sha256` when available,
and your copy of the skill with `client_contract.skill_sha256`: `GET /skill` (MCP
resource `dethrottled://skill`) returns the skill this build ships.
Refresh clients that retain old tool descriptions. Follow [public access](PUBLIC-ACCESS.md)
for remote bearer identity, scopes, proxy routes and namespace handling. Retained
documents are per caller: the raw API keeps its own under `local` and each adapter
token has its own, so a page read on the raw API is `unknown` to MCP's
`document` status lookup. Read and look up through the same door.

MCP serves ten tools by default. `document` and `fetch_job` take an `action`, and
`server_info` a `section`; each refuses an argument that belongs to one of its
other actions rather than dropping it. `MCP_TOOL_PROFILE=core` (or
`dethrottled mcp --tools core`) keeps `search`, `fetch`, `research`, `document`,
`drive` and `server_info`. `search`, `fetch` and `document` carry
`_meta: {"anthropic/alwaysLoad": true}`: a client that defers tool definitions
until the model searches for them (Claude Code's tool search) loads those three
at once and the rest on demand, which measured cheaper per task than deferring
all ten ([agent legwork](../evaluations/agent-legwork-2026-12/README.md)).
`workflow.next_actions` names the 1.12 tool; MCP folds a merged tool's action
into `arguments` so the entry can be called as it stands, and REST keeps it as a
separate `action` field so `arguments` stays a valid body for `endpoint`.

## Pick the shortest useful workflow

| Situation | Start with | Continue when needed |
|---|---|---|
| URL already known | `fetch`, usually with `focus` | Inspect quality, retained document and recovery actions |
| Need source choices | `search` | Read the promising candidates; refine around missing facts |
| Need sources read immediately | `search_and_fetch` | Inspect each read independently |
| Multi-source question | `research` | Inspect coverage/facets, clean/partial sources and unread candidates; the call is bounded by the server's default budget (20 s) or your `max_ms` (`0`: none), with `summary.stopped: time_budget` and the rest under `unread` |
| One site's bounded collection | `crawl_site` | Inspect frontier/failures; continue deliberately within scope |
| Long or previously read document | `document` (`read`, `structure`) | Request offsets, page/row ranges or source images (`image`) |
| Interaction, export, application data | `drive` | Reuse session; snapshot/read state before acting |
| Slow media or independent reads | `fetch_job` (`start`) | Poll by cursor (`read`); `resume` interrupted work explicitly |
| Previously indexed local evidence | `corpus_search` | Read the retained/original source and check its date |

Known URLs do not require a preliminary search. Returned `workflow.next_actions`
and `read_plan` give concrete continuations, not a compulsory script. Select
what advances the actual task; expert controls remain available through schemas.

## Reuse public evidence with Corpus v2

Corpus is optional: normal web search does not require a corpus lookup. Call
`corpus_search` for previously indexed public material. Start with `mode="auto"`
and `support="standard"`; opaque identifiers use lexical lookup, other queries
use the configured MiniLM/E5 retrievers. `mode="lexical"` searches full bounded
text, including unembedded sections; `mode="hybrid"` explicitly fuses lexical
and semantic candidates. Use `domains` for source restrictions and `limit` for
the compact menu. `floor` overrides MiniLM's candidate floor, not E5's or the
support checks. Changing it is not a truth-probability adjustment.
The HTTP equivalent is `GET /corpus/search` with `q` instead of MCP's `query`.

If evidence is empty or incomplete, request `support="broad"`, refine query terms
or use live search. Broad retrieval can recover useful one-model translations
that standard corroboration rejects; it can also return irrelevant candidates.
Inspect `support_status`, `model_scores`, `retrieval_warning` and response-level
`retrieval_warnings`. `answer_support="unverified"` applies to both policies.
Standard checks and model agreement do not establish answer presence or truth.
`count` counts candidates, not subject coverage. Inspect each passage and its bounded
`query_anchors`; unmatched terms may reflect missing evidence or a useful paraphrase.
Model agreement is retriever corroboration, not independent source agreement.

Review `coverage`, omissions, offsets, freshness and `document_available`.
Reopen a valid `document_id` with `document` (`action="read"`); if the handle has expired,
the indexed passage can still be useful or the original URL can be fetched again.
Corpus passages/vectors last 90 days; this does not extend the independent
six-hour search cache, the extraction cache (21 days for articles; minutes for
front pages, live blogs and feeds; one hour for thin, suspect or gated reads) or
retained-document expiry.
`categories="news"` and `profile="news"` use a 30-minute search-cache ceiling;
a tighter caller `max_age` still wins.
Public handles may be reused across callers; private/authenticated/interactive
reads are not automatically promoted into the shared corpus. See [Corpus](CORPUS.md)
for operator budgets, indexing jobs, repair and rollback.

## Search controls

Normal discovery starts with `profile="web", limit=5, ranking="source"; request up to 15 only for a broader menu`.
The web chain (DDG Lite, then Yahoo and Bing pages read directly, then the
browser, then DuckDuckGo's and Brave's onions over Tor, Google last) shares one
ten-choice budget. A search that reaches Tor takes about 5 s when DuckDuckGo's
onion answers (rows `web-ddg-onion`, real links, no dates) and 20 to 60 s when
Brave's does (rows `web-brave-onion`, `destination.inferred: true`: the address
Brave displays). Each provider's attempt in `doors` says `rate_limited`,
`refused`, `no_results`, `resting` or `deadline`, and a Tor-wide one
(`engine: "tor"`) `tor_unavailable`, `tor_bootstrapping`, `busy` or
`not_configured`, rather than an empty `ok`. Yandex and Mwmbl supply small supplements, at most three
URLs each, six total; the complete menu never exceeds fifteen unique URLs.
No automatic DDG pagination fills that menu. Fewer usable results is normal.

| Control | Use and consequence |
|---|---|
| `query` | State the actual information need; refine around a missing fact instead of requesting a huge menu |
| `limit` | 1–15 displayed choices; changing this is not a promise of more upstream searches |
| `profile="fast"` | One round of requests (about 0.7-0.9 s on the server; add your network): web chain, plus Yahoo if it answers within 0.3 s of it (its dates); no Yandex/Mwmbl, no neural rerank |
| `profile="web"` (default) or `"balanced"` (same) | Web chain plus Yahoo beside it (dates for DDG's rows; Bing while Yahoo rests) and Yandex/Mwmbl supplements, waited for up to 1 s; one supplement after every three primary rows |
| `profile="thorough"` | Also Bing's page, and waits for every supplement |
| `profile="news"` | Dated news engines first (DuckDuckGo News, Google News, Qwant News, Reuters, Bing News), then web. Ordered fresh (within a week), undated, older, then front pages, social posts and headline roundups; at most two leading places per site. A SearXNG engine that missed the time cap is listed as `capped` in its attempt, with status `degraded`. Reuters articles usually cannot be read here (DataDome); cite them or read another outlet's report |
| `profile="academic"` | Web plus Crossref/OpenAlex/arXiv specialist discovery |
| `engines` | Explicit comma-separated selection: web/news/mwmbl/crossref/openalex/arxiv/yahoo/yandex/bing; optional exa/tavily/parallel require operator configuration |
| `engines="web"` | Request the primary family without default supplementary providers |
| `destination`, `unresolved` | On Google rows: how the URL was obtained (`redirect`, `direct`, or `cross_engine_match` with `inferred: true`). `unresolved` in the metadata lists Google results whose link Google throttled and no other engine matched: title, snippet and domain only, no URL. Search for the title or read the domain's page instead of guessing a URL |
| `categories` | Empty, `news` or `academic`; follow the transport schema, not a guessed singular `category` |
| `language` | Provider hint; it does not uniformly constrain all primary discovery paths |
| `ranking` | `source` default; `bm25` or `fusion` deliberately opt into alternate ordering |
| `rank` | Legacy lexical-ranking switch; prefer the explicit ranking field when choosing a policy |
| `prefer_domains` | Explicit caller preference, not evidence that a domain supports a claim |
| `recency` | 0–1 freshness bias; inspect publication dates and source relevance yourself |
| `corpus` | 0–20 optional stored-passage candidates before final menu bounding; default 0 |
| `fresh` | Request refresh rather than using cached acquisition |
| `cache_mode` | `use`, `refresh`, `bypass`; bypass avoids both cache reads and writes |
| `max_age` | Optional cache-age bound in seconds; inspect returned cache provenance |
| `diagnostics` (MCP) | Request the richer search envelope; inspect `outcome`, `degraded` and per-provider reports rather than inferring success from legacy `status` |

Search rows also carry `source_type` (`docs`, `paper`, `repo`, `forum`,
`reference`, `news`, `blog`, `other`), `fetch_relevance` (`high`, `medium`,
`low`), `snippet_tokens`, `date_source` (`structured`, `snippet`, `none`) and
`published_age_days`. A relative snippet date carries `date_hint.resolved`,
`precision` and `observed_at`; an impossible, unreadable or contradicted date
appears under `date_hint_rejected`, and the row's `date_source` is then `none`.
`date_agreement` says how many of the engines that returned the row dated it
and how many of those agree with the date shown (`engines_with_date`,
`agreeing`); cite a `1 of 1` date as one engine's. A row merged from copies of the same page at other
addresses lists them under `duplicates`. They also expose `engines_consensus` and
`consensus_score`; `DETHROTTLED_SEARCH_FANOUT=1` adds `fanout_queries`.
The first row and `/v2/search` carry `dated_results`, `date_coverage`,
`deduplication`, `freshness_note`,
`decoy_buckets` and, when enabled, `semantic_cache` hit provenance. Over MCP,
search rows leave out empty fields and the per-engine `search_attempts` log
(about 40% fewer characters); `diagnostics=true` returns the full envelope. `date_source="snippet"` means the date was
parsed from result text, not supplied by the engine; treat it as a lead. A
nonempty `decoy_buckets` report means a low-coherence source was dropped only
because another source proved the query could be echoed.

REST also retains `num_results`/`max_items` compatibility fields; MCP does not
accept every REST alias. A neural `rerank=true` request is unsupported. Do not
invent an XGBoost, model-ranking or pagination parameter. Upstream result lists
and provider agreement are not verified page evidence. Legacy `status="ok"`
means a nonempty menu, not healthy providers. MCP `isError=false` means the tool
ran; decode the diagnostic JSON envelope and inspect `outcome`/`degraded`.
`degraded` means an engine asked during this search failed (`degraded_by` names
them); an engine resting after an earlier refusal was not asked and does not count.
Research reports these diagnostics separately for each query. Corpus hits retain
extraction uncertainty at `provenance.extraction.completeness`; distinguish it
from indexing coverage and answer verification.

Example HTTP request body for a focused specialist menu:

```json
{"query":"structured concurrency task cancellation","profile":"academic","limit":10,"ranking":"source","cache_mode":"use"}
```

## Request controls versus operator settings

Request fields above select supported behaviour for one call. Deployment settings
select which capabilities exist and their resource/admission policy; they are not
extra JSON arguments. Change operator settings only within an authorized deployment
task. Inspect [configuration](CONFIGURATION.md), the selected Compose files and the
running capabilities instead of assuming an exported shell variable reaches a service.
The managed stack isolates its environment; a checkout's `.env` only interpolates
names actually mapped into its services.

| Operator controls | Scope |
|---|---|
| `DETHROTTLED_CHEAP_DISCOVERY` | Enable the static DDG probe before browser fallback; deployment default differs from standalone |
| `DETHROTTLED_SEARXNG_URL`, `DETHROTTLED_BROWSER_SEARCH_URL`, `DETHROTTLED_RENDER_URL` | Configured worker endpoints, not arbitrary per-request proxy choices |
| `DETHROTTLED_READ_PLAN_SECONDS` | Extra recovery admission budget; in-flight transports retain their own deadlines |
| `DETHROTTLED_RENDER_CONCURRENCY` | Shared renderer work capacity; more slots do not defeat upstream blocking |
| `DETHROTTLED_DRIVE_SESSION_TTL`, `DETHROTTLED_DRIVE_MAX_SESSIONS` | Session expiry/capacity and resource pressure |
| `DETHROTTLED_BROWSER_GRAPHICS` | Verified graphics policy; GPU device exposure remains a deployment concern |
| `MCP_MAX_RESULTS`, `MCP_MAX_CHARS` | Adapter ceilings can restrict the core ceilings, not raise them |
| `DETHROTTLED_CLIENT_CONCURRENCY`, `DETHROTTLED_GLOBAL_CONCURRENCY`, `DETHROTTLED_REQUESTS_PER_MINUTE` | Public caller/shared admission and retry behaviour |

These are common operator controls, not an exhaustive replacement for source and
configuration references. Worker CLI profiles, search profiles and read profiles
are different concepts. Do not call a private worker directly to circumvent the
compact public search policy or a caller's security/namespace boundary.

## Read controls

The normal read pipeline automatically assesses and attempts eligible recovery.
Use controls for a concrete need rather than preemptively forcing every expensive
path. Explicit rendering/OCR restrictions still apply during automatic recovery.

| Controls | When to use them |
|---|---|
| `urls` | One to ten known URLs; choose sources for the task rather than fetching every candidate |
| `focus`, `max_chars` | Question-oriented text and an appropriate response budget; text ceilings do not guarantee complete acquisition. The matching passages come back whole, in document order, with `[…]` wherever text was left out (before, between or after them); `evidence` carries each one's `offset` and relevance `rank` |
| `if_changed_from` | A `document_sha256` from an earlier read: the page is read live, and an unchanged one returns `unchanged: true` with no text (a changed one returns in full with `unchanged: false`) |
| `format="text"`, `"links"`, `"html"` | Prose, outbound-link discovery, or source inspection; `focus` requires text |
| `render="auto"`, `"always"`, `"never"` | Default escalation, renderer-first, or no rendering; `never` is the fast path for checking whether links are dead |
| `wait_for`, `render_delay` | Known CSS readiness condition and bounded renderer delay; do not use arbitrary long sleeps as proof of readiness. Setting either (a delay other than 0.5) puts the renderer first under `auto` and is honoured by the cache; `render_options_unused` in `warnings` means it still had no effect, and says why |
| `headed_fallback` | Deliberately request headed recovery for additional failures; challenges/shells can already trigger automatic recovery |
| `recovery="auto"` or `"manual"` | Higher-level navigation/asset recovery on/off; manual does not turn off the underlying acquisition ladder |
| `fresh`, `cache_mode`, `max_age` | Refresh, bypass or bound cached evidence; use the same cache semantics as search |
| `response_format="detailed"` or `"concise"` | Prefer concise for agent reads (MCP default): omits duplicate PDF text blocks and caption cues outside the excerpt, and keeps only the outcome of routine metadata, while retaining warnings, flagged assessments and continuation. REST defaults to detailed; request it explicitly for block text/coordinates or the full metadata. |
| `document_mode="auto"`, `"native"` | `auto` adds ruled PDF tables after the text; `native` returns the text alone |
| `ocr_mode="auto"`, `"always"`, `"never"`, `ocr_language` | Explicit OCR policy and installed language choice; verify uncertain numbers against source pixels |
| `page_start`, `page_end` | Bounded page windows; request another window for later pages |
| `row_start`, `row_end`, `sheet`, `max_cell_chars` | Bounded spreadsheet/table windows and cell clipping controls |
| Read `profile` (REST core) | `fast`, `balanced`, `thorough`; fast prohibits rendering; this is distinct from search profiles and is not a universal MCP argument |

Legacy REST `raw`/`links`/boolean-render aliases are not MCP argument names.
Public adapters set `public_only` and `evidence_namespace` from policy/identity;
clients cannot forge a namespace or disable public-target enforcement. Trusted
raw-API callers have a different boundary. Do not copy those expert raw-core
fields into public MCP calls.

Fetch permits up to 1,000,000 response characters per URL; the normal defaults
are smaller and differ by transport. Research sources default to ten (eight of
2,000 characters over MCP, so a bundle fits a client's tool-output limit), up to twenty,
with a shared 24-candidate pool and at most four replacement primary URLs.
Research excerpts allow up to 120,000 characters per source. These are ceilings,
not a request to fill every budget. See [limits](LIMITS.md).

## Interpret and continue

- `quality=ok` means extraction succeeded. It does not mean the answer is true,
  complete, current or relevant. `thin` retains short HTML evidence; `suspect`
  retains possible mixed-content pollution; `failed` records an unsuccessful read,
  with `failure_kind` (`not_found`, `blocked`, `timeout`, `unreachable`,
  `renderer_unavailable`, `policy_blocked`, `unreadable`, `internal_error`) and a
  first `warnings` entry explaining it. `unreachable` is a host that never
  answered (name not resolved, connection refused); `policy_blocked` with no
  attempts is a target refused before any request (not public on a public-only
  read, or link-local and metadata addresses, which are never read). Reads climb direct, TLS, the renderer and the headed browser; a
  401/403 or challenge goes on to the next step. A 404/410 ends the read: after
  direct and TLS when the error page is a plain "not found" or is titled as one,
  after the renderer when it looks like a JavaScript app, and a headed browser's 404 is a failure,
  never content. Search for the page's current address instead.
  A `gate_page:login|paywall|access_denied|maintenance` warning means the page is
  a wall rather than the requested content, even when it contains long prose.
  `paywall` includes a teaser: the publisher marks the article not free and only
  its opening was served. Report it as unread past that opening. A gated row has
  `quality: thin`, `content_status: gated` and `workflow.state: access_gate` with no
  follow-ups; a rendered or headed retry shows the same wall.
  A `renderer_unavailable:…` warning means the page needed the JavaScript
  renderer and this server could not provide it at that moment (busy, low on
  memory or resting). The result is not cached; fetch again shortly rather
  than treating the page as empty.
  An acquisition attempt with `outcome: "skipped"` and a `waymark:…` reason is
  a step this server has learned the site refuses (for example `waymark:timeout x3`);
  a `waymark_known_wall:…` failure means the site's browser challenge has not
  cleared on recent reads, so it was not tried again. Both are retried
  automatically later; use another source meanwhile. An attempt named
  `api:<site>` (`api:github`, `api:bluesky`, `api:archive` and so on) is an
  official keyless API used in place of the page; when it fails, the normal
  read follows in the same call. Paper
  records from Crossref or OpenAlex are metadata and abstract only
  (`content_status: partial`); follow the DOI or open-access link for full text. A `direct` attempt with
  `no_response_in_3s; tls answered first` means plain HTTP was silent and TLS
  impersonation read the page instead.
- Preserve `warnings`, `source_partial`, `truncated`, `extraction`, acquisition
  attempts/URLs, source dates, `date_source`, `source_type`, `page_type`,
  `fetch_relevance`, `tokens_estimated`, hashes and `read_plan`. `tokens_estimated`
  is a character-based approximation, not a tokenizer count. A long page may still include
  an error banner. Inspect the exact retained ranges rather than deleting a phrase.
- Retain `document_id`/hash and use `document` (`action="read"`) with `offset`/`next_offset`,
  focus and ranges. Use `action="structure"` for blocks, tables and citation positions.
- `document` with `action="image"` needs retained or reacquired matching source bytes. Forward
  its native image blocks to a vision-capable consumer. Changed source bytes need a
  new fetch; text-only clients cannot verify pixels by receiving a placeholder.
- Research's facet ledger and term matches expose evidence/gaps. `partial_sources`
  remain distinct from clean sources; neither constitutes semantic answer verification.
- A `date_hint` with `source: url` comes from a full date in the result's URL; like a
  snippet date it is a lead, not a verified publication date.
- `date_engines` in search metadata, on every profile, says whether the
  date-bearing engines (Yahoo, or Bing while Yahoo rests) answered; `not_requested`
  where the profile does not use them (`news` takes dates from news feeds). With both out, rows without dates mean no
  date source was available, not that the pages are undated; search again later or
  read the pages for their own dates.
- A cached read carries `cached`, `retrieved_at`, `cache_age_seconds` and
  `cache_expires_at`; every fetched row carries `produced_by_version` (the build that
  made it; `unrecorded` for reads cached by an older build). Use
  `cache_mode: refresh` when the age matters. A cached copy over three days old, or
  from a build that did not record its version, carries `stale: true` and a
  `stale_cache` warning; shop product pages are cached for six hours at most.
  Every response's
  `X-Dethrottled-Version` header (over MCP and the REST gateway too, beside
  `X-Dethrottled-Adapter-Version`), and the `version` field of search and research
  envelopes, name the build that served it.
- `content_assessment.assessment_scope` says what was checked: `html_text`,
  `no_content` on a failed read, or `structured_document_not_assessed` for PDF,
  Office and data documents, whose `inspected_chars` of 0 means "not checked".
  `usable_content` is `unverified` on every read (`none` on a failed one): no read
  is certified as answering anything.
- A rendered attempt's `render_browser` records whether the render browser was
  already running (`browser_reused`, `browser_age_seconds`), on a failed render
  too; a failed row also repeats the last one at top level, with `acquisition`,
  `browser_recovery` (a failed headed attempt's polls and navigation) and
  `content_assessment.assessment_scope: no_content`.

## Drive deliberately

Start with an observed URL, then `snapshot` or `read_state`; inspect real selectors,
frames, tabs or same-host application responses before choosing actions. `ok` reports
execution; `access.status` separately describes observed content, challenges or login
walls. A successful click does not establish that the desired page data loaded.
If navigation returns a challenge, keep its HTTP status and inspect the
screenshot. The default failure mode captures the access failure even if the
steps ran. On a same-URL reload, use the final access result for the current
document. A refused iframe's hostname and reason appear in the network policy
events. [Browser operation](DRIVE.md#pixels-events-and-canaries)

| Action family | Current actions |
|---|---|
| Navigation/context | `goto`, `url`, `title`, `tabs`, `switch_tab` |
| Observe | `snapshot`, `read_state`, `text`, `html`, `attr`, `count`, `network`, `history` |
| Interact | `click`, `fill`, `type`, `press`, `select`, `check`, `uncheck`, `hover` |
| Readiness/expansion | `wait_for`, `wait`, `settle`, `scroll`, `expand_details` |
| Retain/export | `download`, `checkpoint` |

Step controls include `selector`, `frame`, `value`, `url`, `ms`, `delay_ms`,
`name`, `index`, `limit` and `max_chars`; applicable fields depend on the action.
Use `ms`, not a guessed `timeout` step field. `network` lists captured same-host
XHR/fetch responses; use `name="body"` and an observed index to read one.
Use a frame CSS selector to scope supported operations; inspect tabs before switching.
See [drive](DRIVE.md) for action-specific value conventions.

Top-level controls include `url`, `steps`, `timeout_ms`, `session`, `operation_id`,
`close_session`, `allowed_hosts`, `canaries`, `include_events`, `screenshot`,
`screenshot_full_page` and `ocr_language`; transport policy supplies namespace/target
controls. `allowed_hosts` contains hostnames without ports. Omit it when validated
navigation can establish the scope. Screenshots support booleans or
`never|failure|canary|always`; preserve the returned image blocks.

Reuse the returned session ID. Use `operation_id` for retrying an identical operation
in an explicit named session; inspect unknown outcomes before repeating a mutation.
Checkpoint retains browser storage/action history, not a live DOM or every tab.
Close sessions when done. Do not navigate directly to a file expecting an HTML app;
read the URL or capture an export through `download`.

A minimal observation request:

```json
{"url":"https://example.com/","steps":[{"action":"snapshot","limit":5}],"screenshot":"never","close_session":true}
```

## Endpoint and tool map

These are core routes. `GET /v2/changelog` with `since` set to a version (MCP resource
`dethrottled://changelog`) lists what changed after the version a client was
written against, with a `breaking` flag per change. Public REST has its own allowlist; the generated references
and connected server control which fields are supported. Framework `/docs` and
`/openapi.json` are separate from the application route table.

| Core method/path | MCP tool or use |
|---|---|
| `POST /search` | `search` |
| `POST /v2/search` | `search` with `diagnostics=true` |
| `POST /fetch` | `fetch` |
| `POST /extract-with-links` | `fetch` with `links=true` |
| `POST /search-and-fetch` | `search_and_fetch` |
| `POST /research` | `research` |
| `POST /drive` | `drive` |
| `POST /site/crawl` | `crawl_site` |
| `POST /documents/read` | `document` with `action="read"` |
| `POST /documents/status` | `document` with `action="status"` |
| `POST /documents/structure` | `document` with `action="structure"` |
| `POST /documents/image` | `document` with `action="image"` |
| `POST /jobs/fetch` | `fetch_job` with `action="start"` |
| `POST /jobs/read` | `fetch_job` with `action="read"` |
| `POST /jobs/cancel` | `fetch_job` with `action="cancel"` |
| `POST /jobs/resume` | `fetch_job` with `action="resume"` |
| `POST /v1/dpr/jobs` | [DPR](DPR.md) HTTP submission for large URL lists |
| `POST /v1/dpr/jobs/read` | DPR progress and evidence pages |
| `POST /v1/dpr/jobs/cancel` | DPR cooperative cancellation |
| `POST /v1/dpr/jobs/resume` | DPR resume of unfinished items |
| `POST /v1/dpr/jobs/retry` | DPR new job for failed items |
| `POST /v1/dpr/resolve` | DPR query to one usable source |
| `GET /corpus/search` | `corpus_search` |
| `GET /corpus/stats` | `server_info` with `section="corpus"` |
| `GET /ready` | `server_info` with `section="ready"` |
| `GET /v2/capabilities` | `server_info` (default `section="capabilities"`) |
| `GET /skill` | MCP resource `dethrottled://skill`: the skill this build ships (sha256 in `X-Dethrottled-Skill-Sha256` and `skill_sha256`) |
| `GET /v2/changelog` | MCP resource `dethrottled://changelog`: what changed in each release, `since` a version, with `breaking` per change |
| `GET /v2/status` | `server_info` with `section="status"` |
| `GET /stats` | `server_info` with `section="stats"` |
| `GET /health` | HTTP identity/liveness; MCP initialization and local adapter health expose separate identity |

## Retry and failure discipline

Poll read jobs using their returned cursor and retry hint. Resume interrupted jobs
without restarting completed positions. Respect 429/Retry-After and distinguish
caller/global admission from upstream refusal. A cooldown expiry is not proof that
an upstream provider recovered. Report exact arguments, timing, versions, request ID,
quality and warnings; exclude credentials/browser storage from evidence archives.

Parse each complete MCP JSON text block separately; do not concatenate blocks
into invalid JSON. Prefer structured content when supplied and retain native image
blocks. The engine supports ordinary HTTP/software clients too; a language model
is not needed to execute these workflows.


## Interpreting readiness and extraction coverage

Readiness reports each engine's last real observation and its age; a cache hit
neither refreshes nor erases it. `initializing` means no search since start-up,
`unobserved` means an engine has not been asked yet, and only an engine seen
failing makes status `degraded`. Status polling sends no upstream search probes. Perform one relevant search when
current evidence is needed. Cached results and timer expiry do not prove recovery.
`extraction.completeness` describes sampled structural coverage, not verified
completeness. Missing samples request inspection; they do not justify blindly
repeating browser actions. Preserve warnings and inspect relevant source HTML or
another representation when the missing evidence matters.
`assessment="thin_primary_compared"` means a small main-content pick was replaced
by a fuller extractor. `extraction_cache_limit` means text stopped at the
retained extraction budget; continue with the retained document rather than
treating the read as complete. `page_metadata_description_added` means a short
read was prefixed with the page's own description (OpenGraph, meta or JSON-LD).
That description is publisher-supplied summary text, not the rendered body.
`title_block_added` means the compact block around the page heading (package
identifiers, versions, tags) was kept in front of the extracted text, and
`identifiers_added` lists declared identifiers (JSON-LD, microdata, citation
meta) that extraction had dropped and were kept with the text. Every read also
returns `page_metadata`: the page's own descriptions, schema types, canonical
URL and identifiers such as a DOI, ISBN, SKU or version. It is what the
publisher declared, not verified content.

## Domain-filter refusals

With [native adblock filtering](ADBLOCK.md), `policy_blocked=adblock` and
`adblock_blocked:` identify a filtering decision. Report it or choose another
source; retrying other tiers cannot override it. `/v2/status`, capabilities and
`/stats` expose list availability and errors. Enabled without valid rules permits
acquisition while retaining existing public-target security.

## Avoid parameter guessing and false empty results

Use `capabilities.request_contracts` for HTTP methods and required fields, then
OpenAPI for constraints. Record the routes a client uses once (`dethrottled routes
record --file routes.json --only "POST /fetch"`) and run `dethrottled routes
check --file routes.json` at start-up: it exits 1 and names the change when a
recorded route is gone, lost a field or now requires one. Research uses `question`, search `query`, corpus GET `q`,
fetch/crawl/job submission `urls`, document reads `document_id` and job polling
`job_id`. MCP tool schemas can use different names. Do not invent aliases.

A REST 200 batch response can include failed sources. A crawl's `no_ok_pages`
outcome exposes that none was rated `ok`; thin/suspect rows and link discovery
remain visible. Job completion is progress, not proof every URL succeeded. An
HTTP admission refusal is not an empty search/fetch. MCP retry metadata lives in
`error.data` and its request ID is correlated when available; respect transport
status and `Retry-After` too.

## Host constraints, field extraction and URL mapping

Use search `domains`/`exclude_domains` when the task requires sources from particular
hosts; `prefer_domains` merely biases order. Includes intersect `site:` constraints,
exclusions win, and hostname validation applies before caps. No extra pagination is
used to fill a filtered menu. When a constrained search is empty, read the diagnostic
envelope (MCP `search(diagnostics=true)`; HTTP `/v2/search` always returns it, and
accepts `diagnostics` as a no-op): unavailable providers, no matching candidates on an observed page
and `constraints_unsatisfiable` are different outcomes. The same filters are available
for `search_and_fetch` and research facets; they constrain discovery, not subsequent
publisher assets or browser navigation. Use explicit browser/network scope separately.

Use fetch `selectors` for named CSS text/attribute fields, not semantic schema inference.
For example `{"price":{"selector":".price"},"links":{"selector":"a[href]","attribute":"href","all":true,"required":false}}`.
Each field supports `max_matches` and `max_chars`; result values have a shared 64,000
character ceiling. Inspect `structured_status.missing` and `truncated_fields` even
when prose quality is `ok`. Missing HTML is explicit, not a fabricated value. Relative
attribute URLs remain relative. Selector acquisition needs HTML and bypasses the
prose-only cache; ordinary fetches retain their existing cache behaviour.

Use `crawl_site(mode="map")` to obtain candidates before evidence reads. Supply HTML
seed URLs or known sitemaps, a compact `max_pages` menu and `max_discovery_requests`.
Mapping reads seeds/nested sitemap indexes; it does not fetch every returned candidate,
retain documents or populate the corpus. `coverage.attempted=0` means no evidence
reads: check `discovery_requests` for actual discovery URL acquisitions and inspect
per-tier attempts for network work. Read selected URLs with fetch afterwards. Normal
`mode="crawl"` retains its previous behaviour. Consult the [API guide](API.md) for
examples, scoping and the distinction between URLs observed and whole-site coverage.

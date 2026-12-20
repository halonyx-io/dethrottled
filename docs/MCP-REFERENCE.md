# MCP tool reference

Generated from the tools/list the adapter serves. The connected server's
`tools/list` schemas are authoritative for runtime validation. Selected numeric
controls are additionally bounded/clamped by adapter/backend code.
Unknown tool arguments are rejected, and so is an argument that belongs to
another action of the same tool. Caller identity and public-target policy
are injected by the adapter; they are not caller-selectable tool arguments.

The default profile registers **10 tools**. See [agent integration](AGENT-UPGRADES.md)
for the autonomous workflow and [public access](PUBLIC-ACCESS.md) for setup.

## Profiles

Set `MCP_TOOL_PROFILE` on the adapters image, or `--tools` on `dethrottled mcp`.

| Profile | Tools |
|---|---|
| `full` | 10: `search`, `fetch`, `research`, `search_and_fetch`, `crawl_site`, `corpus_search`, `drive`, `document`, `fetch_job`, `server_info` |
| `core` | 6: `search`, `fetch`, `research`, `document`, `drive`, `server_info` |
| `legacy` | 21: `search`, `fetch`, `extract_with_links`, `search_and_fetch`, `research`, `drive`, `read_document`, `document_status`, `view_document_image`, `start_fetch_job`, `read_fetch_job`, `cancel_fetch_job`, `resume_fetch_job`, `inspect_document`, `crawl_site`, `corpus_search`, `corpus_stats`, `ready`, `capabilities`, `status`, `stats` |

`legacy` keeps the 1.11 tool names for one release and goes in 1.13. Their
1.12 equivalents:

| 1.11 tool | 1.12 call |
|---|---|
| `read_document` | `document` with `action="read"` |
| `inspect_document` | `document` with `action="structure"` |
| `view_document_image` | `document` with `action="image"` |
| `document_status` | `document` with `action="status"` |
| `start_fetch_job` | `fetch_job` with `action="start"` |
| `read_fetch_job` | `fetch_job` with `action="read"` |
| `cancel_fetch_job` | `fetch_job` with `action="cancel"` |
| `resume_fetch_job` | `fetch_job` with `action="resume"` |
| `extract_with_links` | `fetch` with `links=true` |
| `capabilities` | `server_info` with `section="capabilities"` |
| `status` | `server_info` with `section="status"` |
| `ready` | `server_info` with `section="ready"` |
| `stats` | `server_info` with `section="stats"` |
| `corpus_stats` | `server_info` with `section="corpus"` |

## search

```text
Find pages: ranked results with url, title, snippet and the engines that found each.

profile web (general), news, academic, thorough. Leave engines unset: search falls
back across engines by itself. diagnostics=true adds outcome/degraded and attempts.
domains/exclude_domains restrict hosts; prefer_domains only reorders.
```

| Argument | Type/choices | Required/default | Bounds |
|---|---|---|---|
| `query` | string | required |  |
| `limit` | integer | 5 | >= 1, <= 15 |
| `fresh` | boolean | false |  |
| `rank` | boolean | false |  |
| `corpus` | integer | 0 |  |
| `recency` | number | 0.0 |  |
| `categories` | "" \| "news" \| "academic" | "" |  |
| `language` | string | "" |  |
| `profile` | "fast" \| "web" \| "balanced" \| "thorough" \| "news" \| "academic" | "web" |  |
| `engines` | string | "" |  |
| `ranking` | "source" \| "bm25" \| "fusion" | "source" |  |
| `prefer_domains` | list of string | optional |  |
| `domains` | list of string | optional |  |
| `exclude_domains` | list of string | optional |  |
| `diagnostics` | boolean | false |  |
| `cache_mode` | "use" \| "refresh" \| "bypass" | "use" |  |
| `max_age` | number | optional |  |

## fetch

```text
Read pages you have URLs for: urls=[...], or url="..." for one.

focus returns only the passages relevant to a question, with a document_id for
follow-ups (document action=read). Recovery is automatic, including a browser
for JavaScript pages and challenges; recovery=manual leaves it to you. Follow
workflow.next_actions for continuation, page and row calls. quality=ok means
text was extracted, not that the answer is there; keep partial-read warnings.
format   text (default) | links (anchors kept as markdown) | html (the source)
render   auto (browser only if needed) | always | never (fast tiers only)
page_start/end, row_start/end, sheet  PDF pages and table rows
selectors  {field: {selector, attribute, all, required, max_matches, max_chars}}
         reads the HTML; check structured_status separately from quality
if_changed_from  a document_sha256 from an earlier plain read: an unchanged
         page comes back unchanged=true with no text
links=true  the page's resolved outbound links as well (only urls, max_chars,
         render and fresh apply)
```

| Argument | Type/choices | Required/default | Bounds |
|---|---|---|---|
| `urls` | list of string | optional |  |
| `max_chars` | integer | 12000 | >= 1, <= 1000000 |
| `format` | "text" \| "links" \| "html" | "text" |  |
| `render` | "auto" \| "always" \| "never" | "auto" |  |
| `fresh` | boolean | false |  |
| `cache_mode` | "use" \| "refresh" \| "bypass" | "use" |  |
| `max_age` | number | optional |  |
| `wait_for` | string | "" |  |
| `render_delay` | number | 0.5 | >= 0, <= 5 |
| `headed_fallback` | boolean | false |  |
| `focus` | string | "" |  |
| `response_format` | "detailed" \| "concise" | "concise" |  |
| `recovery` | "auto" \| "manual" | "auto" |  |
| `ocr_language` | string | "" |  |
| `document_mode` | "auto" \| "native" | "auto" |  |
| `ocr_mode` | "auto" \| "always" \| "never" | "auto" |  |
| `page_start` | integer | 1 | >= 1 |
| `page_end` | integer | optional | >= 1 |
| `row_start` | integer | 1 | >= 1 |
| `row_end` | integer | optional | >= 1 |
| `sheet` | string | "" |  |
| `max_cell_chars` | integer | optional | >= 1, <= 1000000 |
| `selectors` | object | optional |  |
| `url` | string | "" |  |
| `if_changed_from` | string | optional | pattern ^[0-9a-f]{64}$ |
| `links` | boolean | false |  |

## research

```text
Gather cited sources and excerpts for a question across several searches: an
evidence bundle for you to assess, not a written report.

queries adds facets (up to ten). max_ms bounds the call (server default 20 s;
0 = no limit); what was read comes back and the rest is listed as unread.
```

| Argument | Type/choices | Required/default | Bounds |
|---|---|---|---|
| `question` | string | required |  |
| `queries` | list of string | optional |  |
| `max_sources` | integer | 10 | >= 1, <= 20 |
| `max_chars` | integer | 12000 | >= 500, <= 120000 |
| `fresh` | boolean | false |  |
| `engines` | string | "" |  |
| `profile` | "web" \| "balanced" \| "thorough" \| "academic" \| "news" | "web" |  |
| `follow_assets` | boolean | true |  |
| `categories` | "" \| "news" \| "academic" | "" |  |
| `response_format` | "detailed" \| "concise" | "concise" |  |
| `domains` | list of string | optional |  |
| `exclude_domains` | list of string | optional |  |
| `max_ms` | integer | optional | >= 0, <= 600000 |

## search_and_fetch

```text
Find pages and read the top results in one call (search options plus fetch's
render, document and OCR options).
```

| Argument | Type/choices | Required/default | Bounds |
|---|---|---|---|
| `query` | string | required |  |
| `limit` | integer | 3 | >= 1, <= 15 |
| `max_chars` | integer | 3000 | >= 1, <= 1000000 |
| `rank` | boolean | false |  |
| `render` | "auto" \| "always" \| "never" | "auto" |  |
| `fresh` | boolean | false |  |
| `document_mode` | "auto" \| "native" | "auto" |  |
| `ocr_mode` | "auto" \| "always" \| "never" | "auto" |  |
| `ocr_language` | string | "" |  |
| `profile` | "fast" \| "web" \| "balanced" \| "thorough" \| "news" \| "academic" | "web" |  |
| `engines` | string | "" |  |
| `ranking` | "source" \| "bm25" \| "fusion" | "source" |  |
| `prefer_domains` | list of string | optional |  |
| `domains` | list of string | optional |  |
| `exclude_domains` | list of string | optional |  |
| `cache_mode` | "use" \| "refresh" \| "bypass" | "use" |  |
| `max_age` | number | optional |  |
| `response_format` | "detailed" \| "concise" | "detailed" |  |

## crawl_site

```text
Read and keep linked or sitemap pages within one site, with coverage.

Seed URLs from one origin (a sitemap.xml works). Returns document handles, failures,
the frontier and continuation_urls for a further bounded run. mode=map lists URLs
from seeds and sitemaps without reading them; max_discovery_requests bounds that.
```

| Argument | Type/choices | Required/default | Bounds |
|---|---|---|---|
| `urls` | list of string | optional |  |
| `max_pages` | integer | 10 | >= 1, <= 50 |
| `max_depth` | integer | 2 | >= 0, <= 5 |
| `path_prefix` | string | "/" |  |
| `render` | "auto" \| "always" \| "never" | "auto" |  |
| `mode` | "crawl" \| "map" | "crawl" |  |
| `max_discovery_requests` | integer | 5 | >= 1, <= 20 |
| `url` | string | "" |  |

## corpus_search

```text
Search evidence kept from earlier public reads. Start with support=standard;
broad adds warned single-model and cross-language candidates. Check each passage's
text and query_anchors: matches are candidates, not verified answers.
```

| Argument | Type/choices | Required/default | Bounds |
|---|---|---|---|
| `query` | string | required |  |
| `limit` | integer | 5 | >= 1, <= 10 |
| `floor` | number | optional |  |
| `mode` | "auto" \| "semantic" \| "lexical" \| "hybrid" | "auto" |  |
| `domains` | list of string | optional |  |
| `support` | "standard" \| "broad" | "standard" |  |

## drive

```text
Operate a real browser in steps, with structured evidence of what happened.

Navigate (url, or a goto step), snapshot to find controls, then act. Reuse the
returned session.id for later calls; close_session when done. allowed_hosts is
derived from navigation URLs unless set (hostnames, no ports).
download   captures a file from a control (selector); returns document_id
network    same-host XHR/fetch responses since the session began; name=body with
           selector=response_id reads one (no headers)
read_state, scroll, expand_details, settle  loading, details and lazy content
checkpoint saves cookies and storage for a restart; frame scopes to an iframe;
           tabs/switch_tab follow popups; history lists recent outcomes
canaries   strings to watch for in the page, title, URL, dialogs and console
screenshot never | failure (default) | canary | always (returned as an image)
```

| Argument | Type/choices | Required/default | Bounds |
|---|---|---|---|
| `steps` | list of BrowserStep | optional |  |
| `session` | string | "" |  |
| `url` | string | "" |  |
| `allowed_hosts` | list of string | optional |  |
| `canaries` | list of string | optional |  |
| `screenshot` | "never" \| "failure" \| "canary" \| "always" | "failure" |  |
| `screenshot_full_page` | boolean | false |  |
| `include_events` | boolean | true |  |
| `close_session` | boolean | false |  |
| `timeout_ms` | integer | 45000 | >= 1000, <= 180000 |
| `operation_id` | string | "" |  |
| `ocr_language` | string | "" |  |

## document

```text
Work with evidence you already retained (a document_id from fetch, crawl or drive),
without another request to the site.

action=read     more text: offset/next_offset, a new focus, page_start/end or
                row_start/end (reparse=true re-reads source bytes)
action=structure  blocks, tables and exact quote selectors (focus, offset, limit)
action=image    source pixels of a PDF page or image (page, crop, max_dimension),
                to check OCR, charts and numbers; needs a vision-capable client
action=status   your retained evidence by url or document_id, optionally compare_to
                another document_id; never contacts the site
The document hash names the retained version, not current web freshness.
```

| Argument | Type/choices | Required/default | Bounds |
|---|---|---|---|
| `action` | "read" \| "structure" \| "image" \| "status" | required |  |
| `document_id` | string | optional |  |
| `url` | string | optional |  |
| `compare_to` | string | optional |  |
| `focus` | string | optional |  |
| `offset` | integer | optional | >= 0 |
| `max_chars` | integer | optional | >= 1, <= 1000000 |
| `limit` | integer | optional | >= 1, <= 100 |
| `page` | integer | optional | >= 1 |
| `crop` | [integer, integer, integer, integer] | optional |  |
| `max_dimension` | integer | optional | >= 512, <= 4000 |
| `page_start` | integer | optional | >= 1 |
| `page_end` | integer | optional | >= 1 |
| `row_start` | integer | optional | >= 1 |
| `row_end` | integer | optional | >= 1 |
| `sheet` | string | optional |  |
| `max_cell_chars` | integer | optional | >= 1, <= 1000000 |
| `reparse` | boolean | optional |  |
| `document_mode` | "auto" \| "native" | optional |  |
| `ocr_mode` | "auto" \| "always" \| "never" | optional |  |
| `ocr_language` | string | optional |  |
| `response_format` | "detailed" \| "concise" | optional |  |

## fetch_job

```text
Durable background reads for many or slow URLs.

action=start   urls plus fetch's read options; returns job_id. Reuse an
               operation_id only to retry the identical request.
action=read    job_id and cursor: new finished sources, next_cursor and
               poll_after_ms. Keep polling until every source is read.
action=cancel  stop scheduling new reads (in-flight reads may finish)
action=resume  continue an interrupted or cancelled job; completed rows stay
Results persist 24 hours across disconnects and restarts.
```

| Argument | Type/choices | Required/default | Bounds |
|---|---|---|---|
| `action` | "start" \| "read" \| "cancel" \| "resume" | required |  |
| `job_id` | string | optional |  |
| `cursor` | integer | optional | >= 0 |
| `urls` | list of string | optional |  |
| `operation_id` | string | optional |  |
| `focus` | string | optional |  |
| `render` | "auto" \| "always" \| "never" | optional |  |
| `max_chars` | integer | optional | >= 1, <= 1000000 |
| `wait_for` | string | optional |  |
| `fresh` | boolean | optional |  |
| `headed_fallback` | boolean | optional |  |
| `page_start` | integer | optional | >= 1 |
| `page_end` | integer | optional | >= 1 |
| `row_start` | integer | optional | >= 1 |
| `row_end` | integer | optional | >= 1 |
| `sheet` | string | optional |  |
| `max_cell_chars` | integer | optional | >= 1, <= 1000000 |
| `selectors` | object | optional |  |
| `document_mode` | "auto" \| "native" | optional |  |
| `ocr_mode` | "auto" \| "always" \| "never" | optional |  |
| `ocr_language` | string | optional |  |
| `response_format` | "detailed" \| "concise" | optional |  |

## server_info

```text
What this server can do and how it is doing; for configuring or diagnosing.

capabilities  installed search, read, browser and corpus features (start here)
status        components, workers and engine health
ready         search-source readiness (not process liveness)
stats         counters: usage per route, loaded models, caches, corpus indexing
corpus        corpus page and passage counts
```

| Argument | Type/choices | Required/default | Bounds |
|---|---|---|---|
| `section` | "capabilities" \| "status" \| "ready" \| "stats" \| "corpus" | "capabilities" |  |

[Documentation home](README.md) · [Agent integration](AGENT-UPGRADES.md)

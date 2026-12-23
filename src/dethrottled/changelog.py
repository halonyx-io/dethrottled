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
    {"version": "1.14.2", "date": "2026-12-23", "changes": [
        _c("fixed", "drive", "Identify explicit challenges on the first navigation response "
           "and preserve the HTTP status. The final result follows the current document after "
           "a same-URL reload."),
        _c("fixed", "drive", "Capture access failures in the default screenshot mode, even when "
           "the browser steps ran. Challenge screenshots wait up to two seconds for visible "
           "content to paint within the request deadline."),
        _c("added", "drive", "Report refused document and asset hosts in network policy events."),
        _c("added", "compose", "Offer an optional IPv6 bridge for the browser worker on "
           "hosts with public IPv6 connectivity."),
    ]},
    {"version": "1.14.1", "date": "2026-12-21", "changes": [
        _c("fixed", "release",
           "1.14.0's prebuilt images were never tagged: collecting the Tor image's Alpine "
           "sources failed because Alpine's GitLab answers CI runners with HTTP 418, and "
           "images are tagged only after their sources are published. The sources are "
           "now fetched from Alpine's official GitHub mirror when GitLab refuses. "
           "1.14.0 on PyPI still works; `stack up` built every image locally."),
        _c("fixed", "ci",
           "The browser image's search check launched Patchright's own Chromium download, "
           "which the ARM64 image no longer contains; it now launches the image's browser."),
    ]},
    {"version": "1.14.0", "date": "2026-12-21", "changes": [
        _c("added", "stack up",
           "`dethrottled stack up --lite` and `--full` choose the stack's shape in one "
           "word; a later `stack up` keeps it. From a checkout, `docker compose -f "
           "docker-compose.yml -f docker-compose.lite.yml up -d` starts the same Lite "
           "stack. Lite leaves out background corpus indexing, multilingual embeddings, "
           "the reranker and Tor; the API and MCP tools are the same. `stack status` "
           "reports the shape and expects the Tor container only when it runs."),
        _c("changed", "Lite",
           "The smaller shape is called Lite, not Light, everywhere: Guided Setup, the "
           "CLI, saved plans and the documentation. A plan saved as `light` still loads "
           "as Lite."),
        _c("changed", "Guided Setup",
           "The first question says what Lite and Full contain and their measured "
           "memory. The plan is shown as one summary line instead of a Compose override "
           "in JSON, an existing file is replaced only after a yes, and the stack can "
           "be started straight from the plan."),
        _c("fixed", "drive",
           "1.13.3's fix for a click or key press that opens a page was incomplete: when "
           "the next page took more than about a second to answer, the step returned "
           "while the old page was still showing, and the next step (a `text` read, for "
           "example) failed. The step now waits until the new page has replaced the old "
           "one, following redirects, and still fails when nothing was opened."),
        _c("security", "dnb image",
           "The published ARM64 browser image (`dethrottled-dnb`, 1.12.0 to 1.13.3) "
           "contained Google's Chrome for Testing and its Widevine module, which may not "
           "be redistributed: Patchright's \"chromium\" download had become Google's "
           "build. It now contains Debian's open-source Chromium, and the release "
           "refuses any image that holds a Google browser, Widevine or an unreviewed "
           "library bundled inside a Python wheel."),
        _c("added", "sources",
           "Every release publishes the corresponding source of its images as "
           "`ghcr.io/halonyx-io/dethrottled-sources:<version>`: each Debian and Alpine "
           "package, and each Python package whose licence is not plainly permissive, "
           "verified against its archive's hashes (scripts/collect_sources.py). Images "
           "are tagged only after their sources are published."),
        _c("changed", "media image",
           "The speech worker builds PyAV 16.1.0 against Debian's FFmpeg 7.1 instead of "
           "using PyAV's wheel, which carried its own FFmpeg, x264 and x265 builds. "
           "Transcripts of the same audio were identical, timestamps included, in WAV, "
           "MP3, Ogg, M4A and MP4. The image is larger (about 1.27 GB on AMD64, from "
           "0.84 GB)."),
        _c("changed", "api image",
           "numpy 2.5.5: its wheel no longer bundles libgfortran and the LGPL libquadmath."),
        _c("changed", "corpus",
           "Multilingual E5 is quantized to int8 when the image is built: about 1% lower "
           "retrieval MRR on an 11-language test, indexing 28% faster on AMD64 and twice "
           "as fast on ARM64, about 320 MiB less memory, and a 1.42 GB API image instead "
           "of 1.97 GB. The corpus evaluations kept the same recall and no hits on "
           "negative questions, so the 0.77 floor stands. Its vectors are a new index; "
           "an existing corpus re-embeds its retained sources in the background, and "
           "`/corpus/stats` shows `index.maintenance.model_refresh` until it is done."),
        _c("changed", "search",
           "MCP search rows leave out empty fields and the per-engine attempt log "
           "(`search_attempts`), about 40% fewer characters for the same results; "
           "`date_engines` stays, `diagnostics=true` still returns the full envelope, "
           "and REST responses are unchanged."),
        _c("changed", "mcp",
           "`search`, `fetch` and `document` carry `anthropic/alwaysLoad`, so a client "
           "that defers tool definitions until the model searches for them (Claude "
           "Code's tool search) loads those three at once and the other seven on "
           "demand. Deferring all ten cost an extra model turn on nearly every task."),
        _c("fixed", "document",
           "A `document` read by offset, with no focus, repeated the focus and excerpts "
           "of the read that first retained the document; it now describes only its own "
           "range."),
    ]},
    {"version": "1.13.3", "date": "2026-12-21", "changes": [
        _c("fixed", "drive",
           "A `click` or `press` that submitted a form was reported failed "
           "(`click_actionability_timeout:detached`) when the next page took longer "
           "than the step's timeout, one second by default, and the remaining steps "
           "were skipped, although the action had landed: on a login form the user "
           "was signed in. The browser counted the wait for the new page inside the "
           "action's own timeout. A main-frame navigation that starts after the action, "
           "or the browser's own record that the click was performed, now means the "
           "step succeeded; the next step waits for the new page's document. A timeout "
           "with no navigation still fails."),
    ]},
    {"version": "1.13.2", "date": "2026-12-21", "changes": [
        _c("fixed", "content_status",
           "A gated page (login, paywall, access denied, maintenance) kept the "
           "page-structure verdict `content_status: complete` beside `quality: thin` and "
           "`gate_page:*`, telling an agent two things. It is now `content_status: "
           "gated`. Every version since gates were added reported `complete`."),
        _c("fixed", "workflow",
           "A gated read's `workflow.next_actions` said \"Reading failed; try explicit "
           "rendered acquisition\" (`render: always`, `headed_fallback`), pointing an "
           "agent at the wall that 1.13.1 stopped the server itself from retrying. A "
           "gated read now has `workflow.state: access_gate`, no follow-ups, and an "
           "instruction to report the content as unread or choose another source; "
           "signing in with `drive` is mentioned only for an account the caller may use."),
        _c("fixed", "concise responses",
           "1.13.1's concise trim dropped `workflow.instruction` whenever there were no "
           "follow-ups, which removed the explanation from walls and refusals. Only a "
           "plain success (`state: evidence_available`) collapses now."),
        _c("fixed", "research",
           "A gated page skipped by research is listed with reason `gated`, not "
           "`empty_content`."),
    ]},
    {"version": "1.13.1", "date": "2026-12-20", "changes": [
        _c("fixed", "gate_page:paywall",
           "A teaser of a subscriber article was returned as `quality: ok`, "
           "`content_status: complete` (the Orlando Sentinel and Denver Post serve one "
           "sentence of the article and mark the page `isAccessibleForFree: false`). A "
           "page whose schema.org data says it is not free, read in under 200 words or "
           "under half its declared `wordCount`, is now a paywall gate (`quality: thin`, "
           "`gate_page:paywall`), and so is rendered text saying an article is available "
           "only to subscribers. A metered page that served its whole text is unchanged."),
        _c("fixed", "read_plan",
           "A paywall now stops recovery before any strategy runs, with "
           "`stop_reason: access_gate`: no browser render of the same wall, and no "
           "publisher JSON alternate, which can carry the subscriber text itself."),
        _c("fixed", "MCP schemas",
           "Seventeen MCP number arguments (`recency`, `corpus`, `max_age`, page and row "
           "numbers) now state the limits the API enforces, so an agent learns them "
           "before calling; `recency` says it is a 0-1 weight, not days (an agent sent "
           "7). A test fails when an MCP limit and the API's disagree."),
        _c("fixed", "concise responses",
           "Timed captions bypassed `max_chars`: a YouTube read asked for 3,000 "
           "characters returned all 1,700 caption cues (176 KB), and Claude Code moves "
           "a tool result over about 45,000 characters out of the model's view, so no "
           "agent could read the transcript. Concise responses keep the text and start "
           "of the cues of the returned text, so a quote keeps its timestamp, and count "
           "the rest in `extraction.presentation.omitted_segments`."),
        _c("changed", "concise responses",
           "Concise rows collapse routine metadata to its outcome and keep anything "
           "that marks a problem whole: `read_plan` becomes its `stop_reason` when no "
           "recovery ran, `workflow` its `state` when there are no follow-ups, "
           "`content_assessment` its verdict unless something was flagged, and "
           "`acquisition` what differs from a plain read. They leave out "
           "`corpus_indexing`, `page_metadata`, a search `snippet` beside page text, a "
           "plain 200 `origin_response`, page `assets` unless the content is in images "
           "(`assets_total` counts them) and URL fields that repeat `url`. PDF pages "
           "state their layout fields once, on `extraction`. Concise research facets "
           "name evidence by source id and leave out per-engine attempts. `detailed` "
           "is unchanged."),
        _c("fixed", "document structure",
           "A line longer than 2,000 characters (a caption transcript is one line) is "
           "split at sentence ends into blocks with exact offsets; 1.13.0 returned a "
           "64,352-character block for `limit: 8`."),
        _c("changed", "MCP research, fetch, fetch_job",
           "Sized so a default response stays under about 40,000 characters "
           "(`evaluations/mcp-output-size`): research reads eight sources of 2,000 "
           "characters over MCP (REST keeps ten of 12,000); `fetch` without "
           "`max_chars` gives two or more URLs a shared 20,000 characters; `fetch_job` "
           "reads return three sources a call unless `limit` (new) asks for up to ten, "
           "and jobs start `concise` like the other reads."),
        _c("changed", "MCP document",
           "`read` and `structure` take the `url` you fetched and use its newest "
           "retained copy; `structure` honours `max_chars` and, concise by default, "
           "no longer repeats each block's text in its citation; `status` accepts "
           "`response_format`. A `fetch_job` read refusal says that read options belong "
           "at `action=start`."),
        _c("fixed", "image builds",
           "The image builds' downloads (Apache Tika, the embedding models, the MCP "
           "registry publisher) retry a refused or failed download for up to ten "
           "minutes, honouring Retry-After; a single 429 from Maven Central failed a "
           "build."),
        _c("fixed", "Retry-After",
           "A busy job queue (`read_jobs_busy`) and a full browser queue "
           "(`drive_queue_full`) now send `Retry-After`, which the MCP adapter passes "
           "on as `retry_after`; 1.13.0 sent none."),
    ]},
    {"version": "1.13.0", "date": "2026-12-20", "changes": [
        _c("removed", "MCP_TOOL_PROFILE=legacy",
           "The `legacy` MCP profile and `dethrottled mcp --tools legacy`, which served "
           "the 21 tool names of 1.11, are gone; `full` (ten tools) and `core` (six) "
           "remain. The 1.11 names map to 1.12 calls in the 1.12.0 entry.", breaking=True),
        _c("removed", "/extract, /search-and-extract",
           "The 410 answers for these routes, removed in 1.10, are gone from the API and "
           "the REST gateway; they now answer 404 like any unknown route.", breaking=True),
        _c("removed", "--profile full",
           "`--profile full` (the same as `media` since 1.12.0) is gone from Compose, "
           "`dethrottled stack` and Guided Setup; use `--profile media`.", breaking=True),
        _c("removed", "layout_tables",
           "`document` structure no longer passes on `layout_tables` from documents read "
           "by the docling worker, which left in 1.12.0."),
        _c("removed", "stack up",
           "`stack up` no longer removes `dethrottled-managed-*` images built before "
           "1.12.0 or stops `browser-search` and `crawl4ai` containers, and its report "
           "no longer has `removed_images`."),
        _c("changed", "docs/OPERATIONS.md",
           "The per-release upgrade notes are gone; the changelog records each "
           "release, and the release audit no longer asks for an upgrade note."),
        _c("added", "release audit",
           "`scripts/release_audit.py --published VERSION` checks every published "
           "artifact: the GitHub release and its tag on main, the README on main, the "
           "GitHub link card, PyPI, the MCP registry, each GHCR image (public, its "
           "platforms, attested), the product page, the deployed API and adapters, and "
           "each copy of the skill an agent keeps. A release is finished when it reports "
           "0. A test now fails when the link-card PNG and its SVG disagree."),
        _c("changed", "README",
           "The README hero and the GitHub link card show the version, read from the "
           "package when the art is built; a test fails when they show another."),
    ]},
    {"version": "1.12.1", "date": "2026-12-20", "changes": [
        _c("fixed", "stack up",
           "On AMD64, `dethrottled stack up` asked the registry for a browser image that "
           "is not published there (it holds Google Chrome) and printed \"no matching "
           "manifest\" before building it. It now downloads the other images and builds "
           "the browser image directly."),
        _c("changed", "README",
           "The README and link-card images show `date_basis`, added in 1.12.0, from the "
           "live response they quote, and a test fails when they show a field a fetch "
           "response does not have. The PyPI badge carries the version in its address, "
           "so a release shows at once instead of after GitHub's six-hour image cache."),
    ]},
    {"version": "1.12.0", "date": "2026-12-20", "changes": [
        _c("changed", "MCP tools",
           "Ten tools instead of 21. `document` takes an `action` (read, structure, image, "
           "status) and replaces `read_document`, `inspect_document`, "
           "`view_document_image` and `document_status`; `fetch_job` (start, read, cancel, "
           "resume) replaces the four `*_fetch_job` tools; `server_info` takes a `section` "
           "(capabilities, status, ready, stats, corpus) and replaces `capabilities`, "
           "`status`, `ready`, `stats` and `corpus_stats`; `fetch` with `links=true` "
           "replaces `extract_with_links`. A merged tool refuses an argument that belongs "
           "to another of its actions instead of dropping it. `MCP_TOOL_PROFILE=legacy` "
           "(or `dethrottled mcp --tools legacy`) serves the 1.11 names until 1.13; "
           "docs/MCP-REFERENCE.md maps each to its new call. `core` is now `search`, "
           "`fetch`, `research`, `document`, `drive` and `server_info`.", breaking=True),
        _c("changed", "workflow.next_actions",
           "Follow-ups name the 1.12 tool, and a merged tool's action is a separate "
           "`action` field (for example `\"tool\": \"document\", \"action\": "
           "{\"action\": \"read\"}`), so `arguments` stays a valid REST body for "
           "`endpoint`. The MCP adapter folds the action into `arguments` (or restores the "
           "1.11 name under `legacy`), so each entry can be called as it stands.",
           breaking=True),
        _c("removed", "layout worker",
           "The optional docling layout worker (`--profile layout`, the `docling-worker` "
           "service and its `layout-models` volume) is gone, with "
           "`DETHROTTLED_LAYOUT_WORKER_URL`, `DETHROTTLED_LAYOUT_PAGE_BUDGET`, "
           "`DETHROTTLED_LAYOUT_WARM_SECONDS`, `workers.layout` in /v2/status and "
           "`read.layout_worker_configured` in capabilities and "
           "`acquisition.layout_worker_configured` and `acquisition.scan_layout_revision` "
           "in fetch rows. On text PDFs the native "
           "reader now matches its tables cell for cell in about a tenth of a second, "
           "where a docling conversion took 14 s for one page and 30 s for five; it was "
           "the heaviest image in the stack (about 3 GB, up to 8 GiB of memory). What is "
           "given up: model-inferred structure for tables without ruling lines and for "
           "tables inside scanned pages, which are now plain text (OCR for scans). "
           "`--profile full` now means the same as `--profile media`.", breaking=True),
        _c("removed", "document_mode",
           "`document_mode` accepts `auto` and `native`; `layout` is refused as an "
           "invalid value (it used to fall back to the native reader with a warning when "
           "no worker ran). Documents retained from a docling read keep their "
           "`layout_tables` in `document` structure until they expire.", breaking=True),
        _c("added", "prebuilt images",
           "Each release publishes its six images (`api`, `dnb`, `tor`, `formats`, `media`, "
           "`adapters`) for AMD64 and ARM64 as `ghcr.io/halonyx-io/dethrottled-<image>:<version>`, "
           "built natively on each architecture, with build-provenance attestations. The "
           "browser image is published for ARM64 only: on AMD64 it contains Google Chrome, "
           "which is not ours to redistribute, so AMD64 hosts build it themselves. "
           "`dethrottled stack up` and `docker compose up -d` download them instead of "
           "building, and build from source only an image they cannot download. "
           "`stack up --build` (or `docker compose up -d --build`) builds every image from "
           "source. `DETHROTTLED_IMAGE_REGISTRY` names a mirror, or, set empty, keeps local "
           "image names that are only ever built."),
        _c("added", "site readers",
           "Official keyless APIs now read Bluesky posts (8.5 s through the browser before, "
           "1.3 s now), Mastodon posts on any server, crates.io (4.3 s to 1.2 s), GitHub "
           "issues, pull requests and gists, GitLab and Bitbucket projects, RubyGems, "
           "bioRxiv and medRxiv, and Internet Archive items, whose books now arrive as "
           "full text instead of a thin page. Reddit, Truth Social, Open Library and "
           "Semantic Scholar have readers too; they refused or rate-limited two unrelated "
           "networks when measured. Every reader falls back to the normal read."),
        _c("added", "page dates",
           "Fetch rows carry date_basis: declared when the page states its date (meta tags, "
           "JSON-LD, microdata, a <time> element or the site's API), inferred when the "
           "extractor read it from the text, none without a date. Both were date_source "
           "page before."),
        _c("added", "comparison",
           "docs/COMPARISON.md compares dethrottled with Firecrawl (self-hosted), Jina Reader "
           "(keyless), Crawl4AI and Playwright MCP: what each can do, a blind benchmark of 50 "
           "fixed pages read twice by each, speed, the context cost of each MCP server's "
           "tools, and Claude Code on 20 tasks with its own web tools or with dethrottled, "
           "with the method, raw records and losses (evaluations/benchmarks-2026-12)."),
        _c("changed", "managed stack images",
           "A managed stack now uses the published image names instead of "
           "`dethrottled-managed-*`, and `stack up` removes those older images once no "
           "container uses them; its report lists them under `removed_images`."),
        _c("changed", "MCP context cost",
           "What an MCP session loads before its first call (initialize instructions and "
           "tools/list) fell from about 10,100 to 5,400 tokens for the default profile and "
           "from 7,000 to 4,100 for `core`, measured by scripts/mcp_tool_cost.py "
           "(evaluations/mcp-tool-cost). The instructions were rewritten at a third of "
           "their length with the same rules, and the advertised schemas drop pydantic's "
           "repeated titles and null alternatives; calls are validated as strictly as "
           "before. Tool descriptions no longer carry docstring indentation on Python "
           "3.12 (the images), which sent four spaces on every line."),
        _c("changed", "PDF reading",
           "PDFs are read with PDFium (pypdfium2, Apache-2.0 or BSD-3-Clause) instead of "
           "PyMuPDF (AGPL-3.0). Text comes in reading order: a two-column paper is read "
           "column by column (PyMuPDF interleaved the columns line by line), and running "
           "headers and footers stay in place. Ruled tables come back with every cell; on "
           "the measured arXiv papers PyMuPDF's detector kept about a third of the numbers "
           "and an eighth of the rows. Text extraction is several times faster, and table "
           "detection about forty times (evaluations/speed-2026-12). Tables drawn without "
           "ruling lines are not detected as tables; their text is still read. A PDF "
           "cached by the old reader is read again on its next request; a PDF read's "
           "`acquisition.pdf_reader` (`pdfium-1`) names the reader that produced it."),
        _c("changed", "EPUB reading",
           "EPUB is read with the Python standard library (zip and XML, following the "
           "spine) instead of EbookLib (AGPL-3.0-or-later). Members over 32 MiB are "
           "refused rather than read into memory."),
        _c("changed", "licences",
           "Nothing under the AGPL is imported into dethrottled's process any more: "
           "`pip install dethrottled[documents]` and the API image are MIT code on "
           "permissive dependencies (THIRD-PARTY-NOTICES.md)."),
        _c("changed", "extraction",
           "Pages of 1 MB or more try the fast extractors first, keeping trafilatura's "
           "titles, authors and dates. Output was identical on all 40 saved pages; "
           "extraction time on them fell 28% (French Wikipedia's Paris article 1.25 s "
           "to 0.62 s)."),
        _c("changed", "OCR",
           "An English image is read by Tesseract once, not twice: the language probe's "
           "output is reused. Same text and confidences on every image compared, "
           "25-47% faster, including images embedded in DOCX, PPTX and EPUB files."),
        _c("changed", "site readers",
           "An official API that refuses (401, 403, 429) or cannot be reached rests on that "
           "host for 15 minutes, so a blocked endpoint costs one call, not one per read. A "
           "missing issue, package, post or item ends the read as not_found, as a missing "
           "question or repository already did."),
        _c("changed", "EPUB",
           "Images are read in reading order and their text placed after their chapter. "
           "The cover and glyph-sized images are skipped, real alt text is used instead of "
           "OCR, an image-only page always keeps its OCR, and other images keep theirs only "
           "when it adds real words. OCR runs several small images at once within a 20 s "
           "budget, past which the read says how many were left. Alice 1.7 to 0.36 s; "
           "Einstein's Relativity complete in 2.3 s instead of partial; Euclid complete "
           "with its equations' alt text."),
        _c("changed", "agent skill",
           "SKILL-dethrottled.md is rewritten for the ten tools and for what changed since "
           "1.11.0: capped results, render tuning and the cache, screenshot modes, the "
           "corrected canaries, stdio MCP and the site readers. It states the release it was"
           " reviewed for, and the release audit fails when that is not the release being "
           "made, or when the skill leaves out a tool it serves or names a removed one. "
           "Copies held by agents refresh from `GET /skill`."),
        _c("fixed", "focused excerpts",
           "A `focus` read and research's evidence excerpts were cut at fixed character "
           "offsets, so a passage could begin or end mid-word (sqlite.org/wal.html began "
           "\"lowing bullets\", cut from \"following\"). Windows now start at a sentence or "
           "word boundary and end at one, and a focused read marks text left out before "
           "its first passage and after its last with `[…]`, as it already did between "
           "passages. Text without spaces, such as Chinese, keeps its edges."),
        _c("fixed", "wall pages",
           "Two kinds of wall were returned as `quality: ok`: a read that the site "
           "redirected to its sign-in form (LinkedIn's feed lands on "
           "`/uas/login?session_redirect=...`) and a paywall that offers to \"subscribe to "
           "unlock this article\" (the FT). Both are now `thin` with a "
           "`gate_page:login` or `gate_page:paywall` warning. Found by the December "
           "benchmark; on its 50 pages the change turned four false successes into honest "
           "failures and changed no other verdict."),
        _c("fixed", "/drive canaries",
           "A canary in the page title counted as execution, so a search page that puts "
           "the query in its server-sent `<title>` looked like it ran a probe. The title "
           "now counts as execution only when script changed it from the one the server "
           "sent (`title_origin`: `server`, `script` or `unknown`). Each match also "
           "lists `reflection_channels` and `execution_channels`; `execution_signal` is "
           "true when the latter is not empty."),
        _c("fixed", "fetch",
           "A short article in heavy markup is no longer sent to the browser. The shell "
           "check now asks whether the page's own `<main>` or `<article>` arrived with "
           "its text, and `navigation_only` is judged on the links inside the main "
           "content, not the sidebar. MDN's status pages were rendered for 2.8 s to get "
           "the same article back; they are now read directly in under 0.1 s. Every "
           "real script shell measured still renders (evaluations/speed-2026-12)."),
        _c("fixed", "page dates",
           "JSON-LD past the first 2 MB of a page is read, so long Wikipedia articles "
           "report the date Wikipedia declares instead of a guess; a document's own "
           "`<time class=\"published\">` counts as declared (RFC 9110 was dated "
           "1998-04-01, taken from an RFC it cites); and month-precision dates such as "
           "`2022-06` parse for age and freshness."),
        _c("fixed", "document re-reads",
           "On an install without the `documents` extra, re-reading a stored PDF "
           "(`reparse`, a row range) failed with HTTP 500. It is now a 422 naming the "
           "missing reader (`document_reader_unavailable:pypdfium2`)."),
    ]},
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

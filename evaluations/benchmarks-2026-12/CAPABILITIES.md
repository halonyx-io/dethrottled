# What each tool can do, December 2026

The same five tools as the [read benchmark](README.md), at the versions measured
there (`results/2026-12-20/versions.json`), each in its free, keyless,
self-hosted form unless a cell says otherwise. Written by dethrottled's
maintainer: every cell says how it is known, and the last section lists what the
others do that dethrottled does not.

**yes** built in · **setup** possible with configuration, a model key or a paid
plan · **no** not available · **untested** not checked here

How each cell is known: **P** a live probe ([`capability_probes.py`](capability_probes.py),
answers in `results/2026-12-20/capability-probes.json`), **S** the tool's source at
the measured version, **D** its documentation, **B** the read benchmark.

| Capability | dethrottled 1.12.0 | Firecrawl 2.11.979, self-hosted | Jina Reader, keyless | Crawl4AI 0.9.6 | Playwright MCP 0.0.88 |
|---|---|---|---|---|---|
| Web search without a key | yes, several engines with fallbacks (P) | yes (P) | no: search needs a key, 401 (P) | no search tool (S) | no |
| JavaScript-rendered pages | yes (B) | yes (B) | yes (B) | yes (B) | yes (B) |
| PDF text | yes: reading order, tables, OCR for scans (B, D) | yes (B) | yes, but anonymous reads of arxiv.org were refused on the day (P, B) | see benchmark (B) | see benchmark (B) |
| Office and OpenDocument files | yes (B, D) | see benchmark (B) | see benchmark (B) | see benchmark (B) | see benchmark (B) |
| Speech-to-text for audio and video | setup: optional worker in the same stack (D) | no such format (S) | no | no | no |
| Click, type and submit forms | yes, `drive` (P) | no: actions need Fire Engine, which is not self-hostable (P); hosted: yes, documented, untested (D) | no | setup: script steps refused by the server by default (P) | yes (S) |
| Browser session kept across calls | yes (D) | no | no | untested (library `session_id`) | yes, one browser per server (S) |
| Run arbitrary JavaScript | no, by design: scoped steps only (S) | hosted only, documented, untested (D) | no | setup: `/execute_js` is off by default (S) | yes (`browser_evaluate`, `browser_run_code_unsafe`) (S) |
| Screenshots | yes (P) | no on self-hosted: the engine failed (P); hosted: yes, documented, untested (D) | yes (P) | yes (P) | yes (S) |
| File downloads | yes, `drive` (D) | no | no | untested | untested |
| Continue a long document later without fetching again | yes, `document` (D) | no | no | no | no |
| Change detection | yes, `if_changed_from` (P) | no on self-hosted: refused (P); hosted: yes, documented, untested (D) | no | no | no |
| Search what was read before | yes, corpus (D) | no | no | no | no |
| Says when a read failed | `quality`, `failure_kind`, wall warnings (B) | `statusCode` and errors (B) | HTTP status and a warning line (B) | `success`, `status_code`, `error_message` (B) | no HTTP status (B) |
| Official site APIs instead of the page | yes, 18 sites (S) | a Wikipedia engine (S) | no | no | no |
| Crawl or map a site | yes, bounded map (D) | yes, crawl and map (S) | no | setup: deep crawl off by default (P) | no |
| Structured extraction without a model | yes, CSS selectors (D) | no: needs an LLM (P) | yes, a CSS target selector (P) | yes, CSS and XPath schemas (P) | through JavaScript (S) |
| LLM or schema extraction | no, by design: no model | setup: a model key (P) | untested | setup: a model key (D) | no |
| Works with no key or account | yes | yes | yes, 20 requests a minute per IP (D) | yes | yes |
| Self-hosted | yes | yes | hosted; a container is documented, untested here (S) | yes | yes |
| MCP tools, definitions per session | 10 tools, about 5,400 tokens (`core`: 6, about 4,100) | separate `firecrawl-mcp`: 30 tools, about 18,700 | hosted: 14 tools, about 3,800 | built in: 7 tools, about 2,500 | 25 tools, about 5,000 |
| Licence | MIT | AGPL-3.0 | Apache-2.0 | Apache-2.0 | Apache-2.0 |
| Default install | about 4.9 GB, 5 images | about 4.6 GB, 5 images | nothing to install | about 8.3 GB, 1 image | about 1.65 GB, 1 image |

Token counts: [`tool_cost.py`](tool_cost.py), counted the same way for every
server (`results/2026-12-20/tool-cost.json`). Firecrawl's MCP server describes
hosted features too; Jina's is its hosted server, listed without a key.

Price, where there is one: self-hosted tools cost their hardware (here one
x86-64 host). Jina's keyless tier is free at 20 requests a minute. Firecrawl's
hosted plans start free at 1,000 pages a month; its Standard plan is $83 a month
for 100,000 credits, about $0.83 per 1,000 basic scrapes (pricing page,
20 December 2026).

## What the others do that dethrottled does not

- **Firecrawl:** LLM extraction to a schema, whole-site crawls, and, on its
  hosted service, browser actions, screenshots and change tracking.
- **Crawl4AI:** many extraction strategies (CSS, XPath, LLM, clustering), deep
  crawls, and a Python library with full browser control.
- **Playwright MCP:** arbitrary JavaScript, drag and drop, file upload and
  device emulation: a complete browser for an agent, without reading or search.
- **Jina Reader:** nothing to install, and hosted search for key holders.

## What only dethrottled does here

Keyless search with fallbacks, speech-to-text, retained documents that can be
continued without another download, change detection and a searchable record of
past reads on a self-hosted install, official site APIs for 18 sites, and a
failure kind on every failed read.

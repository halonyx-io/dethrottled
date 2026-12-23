<!-- mcp-name: io.github.halonyx-io/dethrottled -->
<p align="center">
  <img src="https://raw.githubusercontent.com/halonyx-io/dethrottled/main/docs/assets/hero.svg" alt="dethrottled 1.14.2. Self-hosted search, reading and browser operation with clear evidence when a page blocks access." width="100%">
</p>

<p align="center">
  <a href="https://pypi.org/project/dethrottled/"><img src="https://img.shields.io/badge/PyPI-v1.14.2-22d3ee" alt="PyPI version 1.14.2"></a>
  <a href="https://github.com/halonyx-io/dethrottled/actions/workflows/ci.yml"><img src="https://github.com/halonyx-io/dethrottled/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <img src="https://img.shields.io/badge/API%20keys-none-22d3ee" alt="No API keys required">
  <img src="https://img.shields.io/badge/runs%20on-AMD64%20%7C%20ARM64-334155" alt="Runs on AMD64 and ARM64">
  <a href="https://github.com/halonyx-io/dethrottled/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-334155" alt="MIT license"></a>
</p>

# dethrottled

**The web, self-hosted, for AI agents.**
**Search it. Read it. Drive it. Keep it. No API keys.**

dethrottled is a self-hosted web research stack for AI agents and scripts. In
one service it searches several engines, reads whatever the results point to
(pages, PDFs, spreadsheets, slide decks, scans, audio and video), operates a real
browser when a page needs clicks or forms, and keeps what it read so the next
question starts where the last one stopped. Agents reach it over MCP, programs
over REST or Python. It runs in Docker on your own hardware, AMD64 or ARM64,
with no API keys: in place of a search API, a scraping service, a hosted
browser and a document parser wired together.

Every answer says how good it is. Results carry their quality, warnings,
completeness, dates and provenance, and when something is missing, the exact
next call to make. A failed or thin read is reported as one, never dressed up
as a success.

**New in 1.14.2.** Browser failures are easier to inspect. `/drive` identifies
explicit challenges at navigation, follows the current document after a reload
at the same URL, captures access failures, and reports refused iframe hosts.
Challenge screenshots briefly wait for visible content to paint.
[Browser guide](https://github.com/halonyx-io/dethrottled/blob/main/docs/DRIVE.md) ·
[Changelog](https://github.com/halonyx-io/dethrottled/blob/main/docs/CHANGELOG.md)

## Why dethrottled

- **Keyless, end to end.** Search, rendering, OCR, speech and embeddings run
  locally or against public pages. No account, key or paid
  service is needed; metered providers exist only as explicit opt-ins.
- **Search that keeps working.** When one engine is unavailable, the next one
  answers by itself, and every result lists the engines that found it. As a last
  fallback, search uses the onion services DuckDuckGo and Brave publish for Tor
  (a small container idling at about 50 MB; it can be switched off).
- **Reads modern pages, not just static HTML.** Each read goes only as far as the
  page needs: plain HTTP, a browser-compatible HTTPS client, a JavaScript
  renderer, a real browser.
  Sites with an official keyless API (Stack Exchange, GitHub, GitLab, PubMed,
  npm, crates.io, Bluesky, Mastodon, the Internet Archive and more) are read
  through it, with the normal read behind it.
- **Honest results.** `quality`, `warnings`, partial and truncated flags, attempt
  history, date sources and source hashes travel with the text. In a blind test
  of five free tools on 50 fixed pages (dethrottled 1.12.0, December 2026), it
  read the most pages correctly and passed off the fewest failures as successes
  ([comparison](https://github.com/halonyx-io/dethrottled/blob/main/docs/COMPARISON.md)).
- **Built for agents and scripts.** An MCP server and REST gateway with per-client
  tokens and scopes, an installable agent skill, a CLI, and responses sized for
  context windows: focused excerpts, token estimates and continuation handles.
- **It remembers.** Long documents are kept for follow-up reads, public evidence
  goes into a local searchable corpus for 90 days, and the server learns which
  read steps work for each site.

### What can fail, and what it does about it

| What can fail | What dethrottled does about it |
|---|---|
| A search engine | Several engines, each given a cool-down when it is unavailable: DuckDuckGo, Yahoo, Bing, Brave, Google, Yandex, Mwmbl |
| A search index | Five separate indexes: Bing's (behind DuckDuckGo, Yahoo and Bing), Brave's, Google's, Yandex's and Mwmbl's |
| Network reachability | Direct connections first; the engines' official onion services as a last fallback for search |
| A JavaScript-heavy website | Plain HTTP, a browser-compatible HTTPS client, a JavaScript renderer, then a real browser |
| A page that disappears | Documents kept for follow-up reads, and a local evidence corpus that keeps public evidence for 90 days |
| Your hardware | The same stack on AMD64 and ARM64 |
| A paid provider | None needed: no API key, account or subscription anywhere in the default stack |

## What a result looks like

A real `fetch` response, trimmed:

```json
{
  "url": "https://sqlite.org/wal.html",
  "quality": "ok",
  "tier": "direct/trafilatura",
  "content_status": "complete",
  "page_type": "article",
  "published": "2026-08-25",
  "date_source": "page",
  "date_basis": "inferred",
  "content": "[…]\n\nThis is what happens: - One connection does a checkpoint. This first checkpoint must be complete. In other words, the checkpoint must successfully copy all...",
  "content_chars": 30694,
  "truncated": true,
  "document_id": "doc_97c32718e11944648cd60cd3bf96d5a5",
  "warnings": [],
  "tokens_estimated": 150
}
```

`truncated` is true because `focus` returned only the matching passages, whole
sentences in the order they appear in the page, with `[…]` wherever text was
left out; the full 30,694-character text is kept under `document_id`. The date
came from the page itself, and `date_basis` says whether the page declared it
(`declared`) or it was read from the page's text (`inferred`). When a read is incomplete,
`workflow.next_actions` names the exact call to make next. A failed read says
why: `failure_kind` (`not_found`, `blocked`, `timeout` and so on), a first
`warnings` entry in plain words, and each step it tried in `acquisition_attempts`.

## Quick start

You need Docker Engine with the Compose plugin (v2) on Linux, AMD64 or ARM64.
Docker Desktop must use Linux containers; it was not evaluated as a full stack.
On a host with working public IPv6, Git checkout operators can enable the
[optional browser IPv6 bridge](https://github.com/halonyx-io/dethrottled/blob/main/docs/OPERATIONS.md#optional-browser-ipv6).

### 1. Choose Full or Lite

Both run the same API and MCP server, with every route and tool. Lite switches
off background work to save memory; a call that would use it still answers
(corpus search, for example, still searches whatever was indexed before).

| | Full (the default) | Lite |
|---|---|---|
| Start it with | `dethrottled stack up` (or `--full`) | `dethrottled stack up --lite` |
| Containers | API, browser, SearXNG, format reader, Tor search fallback | The same, without Tor |
| Background corpus indexing | On, with English MiniLM and multilingual E5 embeddings | Off |
| Search over Tor | On, as the last fallback | Off |
| Local search reranker | Off (opt-in) | Off |
| Speech-to-text (optional `media` profile) | Available: a 1.1–1.3 GB image, plus a model downloaded on first use | Not offered |
| Images on disk | About 4.4 GB (AMD64), 4.2 GB (ARM64) | The same, less the 55 MB Tor image |
| Memory, idle | 1.0–1.4 GiB | 1.0–1.3 GiB |
| Memory after a burst of reads | 2.2–3.4 GiB | 1.4–2.2 GiB |

The memory figures are whole fresh 1.14.0 stacks, measured on an x86-64 mini PC
(8 cores, 30 GiB) and an ARM64 board (8 cores, 11 GiB): idle, then after four
concurrent searches with reads and a PDF
([x86-64](https://github.com/halonyx-io/dethrottled/tree/main/evaluations/efficiency/results/2026-12-21-stack-x86_64),
[ARM64](https://github.com/halonyx-io/dethrottled/tree/main/evaluations/efficiency/results/2026-12-21-stack-arm64)).
The browser is most of the idle figure; Full's extra memory after reads is the
corpus embedding models in the API. They describe that test, not a minimum: more
pages at once, large documents and long sessions use more. Plan for 12 GiB of
free disk (15 with speech) to leave room for retained data; under 8 GiB of Docker
memory, use Lite.

Every image is published prebuilt for both architectures except one: **on AMD64
the browser image is built on your machine**, because it contains Google Chrome,
which is not ours to redistribute. That adds a few minutes and a Chrome download
to the first start. On ARM64 the browser image uses Debian's Chromium and is
downloaded like the rest.

### 2. Start it

**Managed from Python (no clone needed):** with Python 3.10+ and Docker,

```sh
python3 -m venv .venv && . .venv/bin/activate
python -m pip install dethrottled
dethrottled stack up            # Full; or: dethrottled stack up --lite
dethrottled stack status
```

The package carries the deployment files. `stack up` checks Docker, the port
and the machine, passes your timezone and language (and, on native Linux, an
accessible GPU) to the browser, downloads the images and waits until the stack
is ready. It remembers the shape: a later plain `stack up` keeps it, and
`--full` or `--lite` switches (nothing is migrated). `stack down` stops it and
keeps its data.

**From a clone, with Docker Compose:**

```sh
git clone https://github.com/halonyx-io/dethrottled.git
cd dethrottled
docker compose up -d --wait                                            # Full
docker compose -f docker-compose.yml -f docker-compose.lite.yml up -d --wait   # Lite
curl -fsS http://127.0.0.1:8787/health
```

Compose pulls the release's prebuilt images and builds any it cannot pull. Add
`--build` to build every image from your checkout instead, for example to run
your own changes.

**Guided Setup (a stack sized for your machine):**

```sh
dethrottled stack configure
```

It asks Lite or Full, then about clients, CPU budgets, the GPU and the browser's
network mode, shows the plan in plain words, saves it when you confirm and offers
to start it ([Guided Setup](https://github.com/halonyx-io/dethrottled/blob/main/docs/GUIDED-SETUP.md)).

### 3. Try it

Search:

```sh
curl -sS http://127.0.0.1:8787/v2/search \
  -H 'Content-Type: application/json' \
  -d '{"query":"sqlite write-ahead logging","limit":5}'
```

Read a page, keeping only the passages about one topic:

```sh
curl -sS http://127.0.0.1:8787/fetch \
  -H 'Content-Type: application/json' \
  -d '{"url":"https://sqlite.org/wal.html","focus":"checkpoint","max_chars":600}'
```

`/fetch` takes one page as `url` or up to ten as `urls`.

### 4. Connect an agent

An MCP client on the same machine (Claude Code, Claude Desktop, Codex, Cursor
and others) gets the ten tools from the stdio server, which talks to the local
API:

```sh
claude mcp add dethrottled -- uvx dethrottled mcp
```

Other clients take the same command in their JSON configuration
([examples](https://github.com/halonyx-io/dethrottled/blob/main/docs/QUICKSTART.md#connect-an-mcp-client)).
`--tools core` keeps six tools for a smaller context.

> [!IMPORTANT]
> The raw API on `127.0.0.1:8787` has **no authentication** and is meant for the
> same machine only. Do not publish it to a network, a tunnel or a reverse
> proxy. To serve other devices or a hosted agent, run the
> [authenticated REST and MCP adapters](https://github.com/halonyx-io/dethrottled/blob/main/docs/PUBLIC-ACCESS.md)
> (per-client bearer tokens and scopes) and publish only those, behind TLS.

## What it does

### Search

A search asks DuckDuckGo first. If it is unavailable, Yahoo's and then Bing's
result pages are read directly, then the browser tries DuckDuckGo. If none of
those answers, the same search goes to the onion services the engines publish
for Tor users: DuckDuckGo's first, then Brave's (its own index). Google in the real browser comes
last. Alongside that chain:

- **Yahoo's page** runs beside DuckDuckGo. It lists most of the same pages and
  shows their dates, so DuckDuckGo's results pick those dates up. When Yahoo
  is unavailable, Bing's dated snippets stand in, and `date_engines` says which date
  source answered.
- **Yandex** (through a bundled SearXNG) and **Mwmbl** add results from indexes
  of their own. One of them follows every three primary results, so they are
  visible at small limits.
- The menu holds at most fifteen unique results. One page reached under several
  addresses comes back once, keeping everyone's dates and provenance, and
  `engines` lists every engine that found it.
- **The Tor fallback is on by default** and is almost never used: it runs only
  when every route above is unavailable, so it costs a small idle `tor`
  container (about 50 MB of memory). It reaches only those onion services, never
  general sites, and a provider that keeps declining is given a cool-down. Set
  `DETHROTTLED_TOR=0` to switch it off completely (nothing then connects to
  Tor); `/v2/status` shows its state under `components.tor_search`.
- Google's result links go through redirect URLs. When a destination cannot
  be resolved it is matched to another engine's copy (marked as inferred) or
  listed under `unresolved`; dethrottled never invents a URL.

| Profile | What it does |
|---|---|
| `web` (default) | The chain plus Yahoo, Yandex and Mwmbl, waiting at most 1 s for the extras (2.5 s for Mwmbl, which is slower) |
| `fast` | One quick round: the chain plus Yahoo if it answers within 0.3 s, and never the opt-in reranker |
| `thorough` | Also Bing's page, and waits for every engine |
| `news` | Dated news engines first (DuckDuckGo News, Google News, Qwant News, Reuters, Bing News), freshest first |
| `academic` | Adds Crossref, OpenAlex and arXiv |

You can restrict, exclude or prefer domains, and opt in to a local Ettin
reranker for the top of the list.

### Read almost anything

<p align="center">
  <img src="https://raw.githubusercontent.com/halonyx-io/dethrottled/main/docs/assets/escalation.svg" alt="A read climbs from plain HTTP to a browser-compatible HTTPS client, a JavaScript renderer and a real browser, assessing the result after every step and returning evidence with its quality, warnings and next steps." width="100%">
</p>

After every attempt the result is assessed. Is there readable text? Is this an
app shell waiting for JavaScript, a verification page, an error banner or a teaser?
A short page with no sign of JavaScript-built content is taken as it is; a
script shell goes on to the renderer. When a page needs more than rendering, a
read planner tries the fix it observed: scrolling a feed, expanding collapsed
sections, waiting out a loading state, or following the publisher's own
alternative format.

The same `fetch` call reads:

| Source | What you get |
|---|---|
| Web pages | Main text with title, publisher-declared dates and identifiers (DOI, ISBN, package versions) |
| PDF | Text in reading order (columns too), ruled tables, page ranges, and Tesseract OCR for scans |
| Office and OpenDocument | DOCX, PPTX, XLSX, XLS, ODT, ODS, ODP, EPUB, RTF, legacy DOC/PPT, MSG and XLSB |
| Data and text | CSV and TSV row windows, JSON, XML, Markdown, plain text |
| Feeds | RSS and Atom as dated items, newest first |
| Archives and email | ZIP, TAR and GZIP members; EML messages and attachments |
| Media | Captions and subtitles, image OCR, and speech-to-text for audio and video with the optional speech worker |

### Drive a real browser

When reading isn't enough, `/drive` hands your agent a real browser session:
snapshot the page's controls, click, fill and submit forms, switch tabs and
frames, capture network responses, download files and take screenshots. Sessions
persist across calls, can be restored after a worker restart from a checkpoint
you save, and stay inside the hosts you allow.

The response separates step execution from page access. A navigation can
complete with HTTP 403 and still report `challenge`. The default
`screenshot: failure` captures access failures, even when the requested
steps ran. The browser gives a challenge screen up to two seconds to paint
within the request deadline before taking the picture.

<img src="https://raw.githubusercontent.com/halonyx-io/dethrottled/main/docs/assets/drive-screenshot-comparison.png" alt="Controlled HTTP 403 fixture. The 1.14.1 capture is blank, while 1.14.2 shows the verification notice after waiting for paint." width="100%">

```sh
curl -sS http://127.0.0.1:8787/drive \
  -H 'Content-Type: application/json' \
  -d '{"url":"https://example.com/","session":"demo","allowed_hosts":["example.com"],"steps":[{"action":"snapshot","limit":10}]}'
```

The browser runs as its own user behind a kernel firewall: it can reach public
addresses and nothing on your network. It uses your real GPU when one is
available, and your machine's timezone and language.

### Research in one call

`/research` takes a question, searches several angles, reads the most promising
sources in parallel and returns an evidence bundle: excerpts matched to your
question, with the gaps it could not cover. Mirrors and duplicate copies are
collapsed so the bundle contains distinct sources. No model writes an answer;
your agent does that with the evidence in hand. It stops after 20 s by default
(set `max_ms` for your own budget, `0` for none) and returns what it has read by
then, listing the rest as unread.

```sh
curl -sS http://127.0.0.1:8787/research \
  -H 'Content-Type: application/json' \
  -d '{"question":"How does Python sqlite3 create an in-memory database?","max_sources":4}'
```

### Keep and reuse evidence

- **Retained documents.** Every read gets a `document_id`. Page through a long
  PDF, jump to a table's rows or view the source page as an image, without
  fetching it again.
- **A shared corpus.** Public reads are indexed in the background, lexically and
  with local MiniLM/E5 embeddings, and kept for 90 days. `corpus_search` finds
  passages across everything read before.

### Batches for scripts: DPR

[DPR](https://github.com/halonyx-io/dethrottled/blob/main/docs/DPR.md) is the lightweight path for lists of URLs: up to 500 per job from
a CSV or text file, lean 2,000-character rows by default, durable across
restarts, exported as JSONL, CSV or extracted files. `resolve` turns one search
into the first usable page. Five uncached pages take a few seconds.

### And more

- **Site mapping and crawling** within one site, with explicit page and path
  bounds.
- **Field extraction.** Named CSS selectors pull exact values out of a page
  without a model.
- **Change checks.** Pass the hash of an earlier read and `fetch` answers
  `unchanged: true` without sending the page again.
- **The skill comes with the server.** `GET /skill` (or the MCP resource
  `dethrottled://skill`) returns the agent skill this build ships, with its
  sha256, so an agent can check its copy without GitHub.
- **Ad and tracker blocking.** [HaGeZi Multi PRO](https://github.com/halonyx-io/dethrottled/blob/main/docs/ADBLOCK.md) filtering is on by
  default across every fetcher and browser.
- **Health you can read.** `/health` is liveness; `/ready` and `/v2/status` say
  `ok`, `degraded` (an engine was seen failing) or `initializing` (no search yet
  since start-up), and `/v2/status` shows which search engines are resting. A
  search is `degraded` only when an engine it asked failed (named in
  `degraded_by`), not when one is resting after an earlier refusal.

## Connect your agent

| You use | Connect with |
|---|---|
| An MCP client on the same machine (Claude, Codex, Cursor and others) | `uvx dethrottled mcp`: the same tools over stdio ([setup](https://github.com/halonyx-io/dethrottled/blob/main/docs/QUICKSTART.md#connect-an-mcp-client)) |
| An MCP client elsewhere | The [MCP adapter](https://github.com/halonyx-io/dethrottled/blob/main/docs/PUBLIC-ACCESS.md): Streamable HTTP at `/mcp` with a bearer token |
| Your own code, remotely | The authenticated [REST gateway](https://github.com/halonyx-io/dethrottled/blob/main/docs/PUBLIC-ACCESS.md), same routes as the [HTTP API](https://github.com/halonyx-io/dethrottled/blob/main/docs/API.md) |
| Python | The [Python package](https://github.com/halonyx-io/dethrottled/blob/main/docs/PYTHON.md) |
| A coding agent that reads skills | The [agent skill](https://github.com/halonyx-io/dethrottled/blob/main/SKILL-dethrottled.md) and the [client playbook](https://github.com/halonyx-io/dethrottled/blob/main/docs/AGENT-PLAYBOOK.md); MCP clients can also read the skill from the server itself as the `dethrottled://skill` resource |
| A shell script | The `dethrottled` CLI and [DPR](https://github.com/halonyx-io/dethrottled/blob/main/docs/DPR.md) for batches |

## Honest limits

- Some sites do not allow automated access. Those reads fail and say so.
- Search depends on upstream engines, which rate-limit, change their pages and
  sometimes return placeholder results to automated clients. dethrottled gives an
  unavailable engine a cool-down and moves on.
- Search over Tor is slower: DuckDuckGo's onion took 2.5 to 10 s a search, and
  shows no dates (a date in a result's URL is still used). Brave's onion took 8
  to 60 s and does not show its result links, so its addresses come from the URL it
  displays and are marked as inferred. A result that shows no address is matched to another
  engine's copy of the same page or listed under `unresolved`, never guessed.
  Where Tor is unavailable, the fallback reports itself down and searches go on
  without it. Once another engine has answered, a search waits at most 20 s for
  the chain and marks it `capped` rather than sitting out the onion deadline.
- Search dates come from what engines show: a provider's own date where there is
  one, otherwise a lead from the snippet or a date in the page's URL, labelled as
  such. A result with none of those has no date.
- "Readable" is not "correct". OCR and speech can misread, and a page can be
  wrong. dethrottled reports evidence; it does not verify claims.
- dethrottled reads pages on a person's or agent's behalf, like a browser does,
  so it does not consult `robots.txt` (a convention for crawlers); it is not a
  crawler and you are responsible for how you use it. Use the [authenticated adapters](https://github.com/halonyx-io/dethrottled/blob/main/docs/PUBLIC-ACCESS.md) and network
  isolation when anyone else can reach it.

## Who this is not for

- **Teams that want zero operations.** dethrottled is a Docker stack you run,
  update and watch. A hosted API is less work.
- **Getting past bot protection.** It solves no CAPTCHA, buys no proxies and
  gets past no paywall or login. A blocked read is reported as blocked.
- **Bulk scraping.** It reads like a person researching: polite per-site
  spacing, a handful of pages per question. It is not a crawler farm.

## How it compares

dethrottled is young and has one maintainer; the tools below are more mature
and more widely used. What it offers is all of these jobs in one keyless,
self-hosted stack, with every result reporting how good it is.

| Tool | What it covers | Keys and hosting |
|---|---|---|
| [Firecrawl](https://docs.firecrawl.dev/contributing/open-source-or-cloud) | Scraping and crawling to markdown | Hosted API with a key, or self-host the AGPL-3.0 core |
| [Jina Reader](https://jina.ai/reader) | One page to clean text | Hosted; works without a key at a low [rate limit](https://jina.ai/api-dashboard/rate-limit/) |
| [Crawl4AI](https://github.com/unclecode/crawl4ai) | Crawling and extraction library | Self-hosted, Apache-2.0 based |
| [Playwright MCP](https://github.com/microsoft/playwright-mcp) | Browser control for agents | Self-hosted, Apache-2.0; no search or document reading |
| [Browserbase](https://www.browserbase.com/pricing) | Hosted browsers | API key, billed by use |
| dethrottled | Search, page and document reads, a real browser, an evidence corpus | Self-hosted, MIT, no keys |

On 50 fixed public pages (articles, JavaScript apps, PDFs, Office files,
blocked and walled sites), each read twice by every tool in its free form and
graded blind on 20 December 2026. This measured **dethrottled 1.12.0**; it has
not been rerun since.

| Tool | Correct reads | False successes | Median time |
|---|---|---|---|
| dethrottled 1.12.0, after the wall fix (rerun) | 74 of 100 | 2 | 1.0 s |
| dethrottled 1.12.0, original run | 74 of 100 | 6 | 1.0 s |
| Firecrawl, self-hosted | 55 | 12 | 0.9 s |
| Jina Reader, keyless | 50 | 21 | 2.7 s |
| Crawl4AI | 36 | 20 | 0.7 s |
| Playwright MCP | 36 | 32 | 0.5 s |

A false success is a tool saying it read a page when it returned a block, a
wall, an error or nothing useful. The benchmark found two kinds of wall that
1.12.0 passed off as content; they were fixed the same day and dethrottled's 50
pages rerun, which is the first row. The other tools keep their original runs.

Claude Code given dethrottled instead of its own web tools answered more
questions correctly at a lower cost per correct answer. On 16 fixed tasks
weighted toward real legwork (long PDFs, office files, heavy news pages), its
first round with 1.14.0 answered 16 of 16 against 13, at $0.097 per correct
answer against $0.116, in 10.3 s median against 17.0 s, with 27 tool calls
against 64. Built-in tools stay about half the price on easy lookups, where a
small model's short extract is enough. The losses, the method and its limits,
what each tool can and cannot do, and everything not tested are in
[How dethrottled compares](https://github.com/halonyx-io/dethrottled/blob/main/docs/COMPARISON.md).

## Responsible use

dethrottled is built to read the web on behalf of a person or an agent doing
research: a handful of searches and the pages they point to, the way someone
working in a browser would. It is not a bulk crawler.

- **No CAPTCHA solving, proxy networks or paid unblocking services.** The only
  alternative network route is Tor, and only to the onion services DuckDuckGo
  and Brave publish for search.
- **Polite by default.** Requests to the same site are spaced at least 1.5 s
  apart, a read stops at the first step that works, and a search engine that
  declines is given a cool-down rather than retried.
- **Your responsibility.** Follow the terms of the sites you read and the laws
  that apply to you. Do not use it to overload a site, to collect personal data
  at scale, or to get past logins or paywalls you are not entitled to use.
- **Security issues:** see [SECURITY.md](https://github.com/halonyx-io/dethrottled/blob/main/SECURITY.md).

## Documentation

| Start here | For |
|---|---|
| [Quick start](https://github.com/halonyx-io/dethrottled/blob/main/docs/QUICKSTART.md) | Install, first requests, everyday use |
| [Client playbook](https://github.com/halonyx-io/dethrottled/blob/main/docs/AGENT-PLAYBOOK.md) | How agents should call each tool and read each field |
| [HTTP API](https://github.com/halonyx-io/dethrottled/blob/main/docs/API.md) | Routes, examples and the [request reference](https://github.com/halonyx-io/dethrottled/blob/main/docs/HTTP-REFERENCE.md) |
| [Browser operation](https://github.com/halonyx-io/dethrottled/blob/main/docs/DRIVE.md) | Actions, sessions, scope, checkpoints and downloads |
| [Reading and evidence](https://github.com/halonyx-io/dethrottled/blob/main/docs/DEPENDABLE-WORKFLOWS.md) | Formats, OCR, PDF tables, spreadsheets and continuation |
| [Configuration](https://github.com/halonyx-io/dethrottled/blob/main/docs/CONFIGURATION.md) | Workers, profiles, models and tuning |
| [Requirements](https://github.com/halonyx-io/dethrottled/blob/main/docs/REQUIREMENTS.md) | Hardware, memory and disk |
| [Operations](https://github.com/halonyx-io/dethrottled/blob/main/docs/OPERATIONS.md) | Upgrades, optional browser IPv6, backups and releases |
| [All documentation](https://github.com/halonyx-io/dethrottled/blob/main/docs/README.md) | Everything else |

## Contributing

Read [AGENTS.md](https://github.com/halonyx-io/dethrottled/blob/main/AGENTS.md) before changing code. It sets out the rules
contributors (human or AI) follow here, and the checks a change must pass.

What comes next is in the [roadmap](https://github.com/halonyx-io/dethrottled/blob/main/ROADMAP.md);
bugs and ideas go in [issues](https://github.com/halonyx-io/dethrottled/issues).

This checkout is **1.14.2**. A running service reports its own version at `/health`.

## License

dethrottled's own code is [MIT](https://github.com/halonyx-io/dethrottled/blob/main/LICENSE). The default Docker stack also runs
third-party software under its own licences. Nothing under the AGPL runs inside
dethrottled's own process: SearXNG (AGPL-3.0) runs unmodified in its own
container, and on AMD64 the browser worker runs Google Chrome, which is
proprietary and downloaded from Google when the image is built on your machine
(no published image contains Chrome; the published ARM64 browser image uses
Debian's open-source Chromium). Each release publishes the corresponding source
of everything in its images beside them, as `dethrottled-sources`. Running it
for yourself adds no obligations. If you modify it and let
other people use it over a network, or mirror or redistribute the images, read [third-party notices](https://github.com/halonyx-io/dethrottled/blob/main/THIRD-PARTY-NOTICES.md) first.

Maintained by [Halonyx](https://github.com/halonyx-io)

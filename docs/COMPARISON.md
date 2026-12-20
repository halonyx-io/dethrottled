# How dethrottled compares

One page for the measured comparison with four other keyless or self-hosted
tools: what each can do, how well each reads, how fast, and what each costs an
agent's context. dethrottled's maintainer wrote it and ran the measurements, so
every number links to its method and raw records, and the losses are reported
with the wins.

Measured on 20 December 2026 on one x86-64 host, with each tool in its free,
keyless, self-hosted form: dethrottled 1.12.0, Firecrawl 2.11.979 (self-hosted,
no keys), Jina Reader (the hosted keyless tier), Crawl4AI 0.9.6 and Playwright
MCP 0.0.88.

## 1. What each tool can do

The full table, with how each cell is known (live probe, source, documentation
or benchmark), is in [CAPABILITIES.md](../evaluations/benchmarks-2026-12/CAPABILITIES.md).
In short:

| | dethrottled | Firecrawl | Jina Reader | Crawl4AI | Playwright MCP |
|---|---|---|---|---|---|
| Keyless web search | yes | yes | no (key) | no | no |
| PDF and Office text | yes | yes | yes | no (in this test) | no |
| Click, type, submit forms | yes | hosted only | no | off by default | yes |
| Arbitrary JavaScript | no, by design | hosted only | no | off by default | yes |
| Screenshots | yes | hosted only | yes | yes | yes |
| Speech-to-text | optional worker | no | no | no | no |
| Continue a long document later | yes | no | no | no | no |
| Change detection | yes | hosted only | no | no | no |
| Search past reads | yes | no | no | no | no |
| Crawl a whole site | bounded map | yes | no | off by default | no |
| LLM extraction to a schema | no, by design | with a model key | untested | with a model key | no |
| Licence | MIT | AGPL-3.0 | Apache-2.0 | Apache-2.0 | Apache-2.0 |

What the others do that dethrottled does not: Firecrawl's LLM extraction and
whole-site crawls; Crawl4AI's extraction strategies and its Python library;
Playwright MCP's arbitrary JavaScript, drag and drop and file upload; Jina's
zero install.

## 2. How well each reads, and how fast

Fifty fixed public pages in ten categories, read cold by every tool, twice,
graded by fixed checks and a blind judge
([method, pages and raw records](../evaluations/benchmarks-2026-12/README.md);
the pages, facts, signals and judge were committed before the first run).

| Tool | correct | partial | honest failure | **false success** | median | p90 |
|---|---|---|---|---|---|---|
| dethrottled 1.12.0 | 74 | 0 | 24 | **2** | 1.0 s | 4.1 s |
| Firecrawl (self-hosted) | 55 | 2 | 31 | **12** | 0.9 s | 2.4 s |
| Jina Reader (keyless) | 50 | 4 | 25 | **21** | 2.7 s | 13.2 s |
| Crawl4AI | 36 | 2 | 42 | **20** | 0.7 s | 2.0 s |
| Playwright MCP | 36 | 0 | 32 | **32** | 0.5 s | 1.6 s |

Out of 100 reads each. A **false success** is a tool saying it read the page
when it returned a block, wall, error or cookie page, a page that does not
exist, or none of the expected facts. For walls and missing pages, an honest
failure is the right answer.

Two rows differ from the frozen run, both explained in the
[benchmark README](../evaluations/benchmarks-2026-12/README.md#corrections-made-after-the-run):

- **dethrottled** is shown after a fix the benchmark prompted. The frozen run
  had 74 correct, 20 honest failures and 6 false successes; four of those were
  a LinkedIn sign-in form and an FT paywall passed off as content, now caught.
  The rerun changed no other verdict.
- **Playwright MCP** is shown with its real success signal (it reports the HTTP
  status, which the frozen harness ignored). Frozen: 2 honest failures,
  62 false successes.

Where the time goes: dethrottled is as fast as the others on articles, docs,
PDFs and Office files (0.3 to 0.8 s median). It is slower where it does more:
sites that refuse datacenter clients (4.5 s, and it was the only tool to read
all ten) and bot-challenge pages (3.6 s), where it tries a real browser before
reporting a block.

## 3. What each costs an agent

| | Tools | Definitions per session | Price |
|---|---|---|---|
| dethrottled `full` | 10 | about 5,400 tokens | free, self-hosted |
| dethrottled `core` | 6 | about 4,100 tokens | free, self-hosted |
| dethrottled 1.11.4, before the merge | 21 | about 10,100 tokens | |
| Firecrawl MCP | 30 | about 18,700 tokens | free self-hosted; hosted from $0.83 per 1,000 pages |
| Playwright MCP | 25 | about 5,000 tokens | free, self-hosted |
| Jina MCP (hosted) | 14 | about 3,800 tokens | free at 20 requests a minute |
| Crawl4AI | 7 | about 2,500 tokens | free, self-hosted |

Counted the same way for every server: the tool names, descriptions and input
schemas, plus the server's instructions, at about four characters a token
([tool_cost.py](../evaluations/benchmarks-2026-12/tool_cost.py)).

Install size: dethrottled's default stack is about 4.9 GB in five images;
Firecrawl's about 4.6 GB in five; Crawl4AI one 8.3 GB image; Playwright MCP one
1.65 GB image; Jina's hosted tier nothing.

## 4. A frontier agent with and without dethrottled

Pending: Claude Code, with only its own web tools or with only dethrottled, on
twenty fixed tasks ([tasks](../evaluations/benchmarks-2026-12/agent-tasks.json),
[harness](../evaluations/benchmarks-2026-12/agent.py)).

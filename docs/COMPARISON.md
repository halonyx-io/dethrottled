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

> [!NOTE]
> **The read benchmark measured dethrottled 1.12.0, not the current 1.14.0.**
> The read benchmark (section 2) and the first agent comparison (section 4) have
> not been rerun since. Releases since 1.12.0 changed how walls are reported,
> response sizes and the browser's handling of form submits; none was measured
> against the other tools. The tool-definition sizes in section 3 come from
> 1.13.1, and the legwork experiment at the end of section 4 from a 1.14.0
> candidate.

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
| dethrottled 1.12.0, after the wall fix (rerun) | 74 | 0 | 24 | **2** | 1.0 s | 4.1 s |
| dethrottled 1.12.0, original frozen run | 74 | 0 | 20 | **6** | 1.0 s | 3.9 s |
| Firecrawl (self-hosted) | 55 | 2 | 31 | **12** | 0.9 s | 2.4 s |
| Jina Reader (keyless) | 50 | 4 | 25 | **21** | 2.7 s | 13.2 s |
| Crawl4AI | 36 | 2 | 42 | **20** | 0.7 s | 2.0 s |
| Playwright MCP | 36 | 0 | 32 | **32** | 0.5 s | 1.6 s |

Out of 100 reads each. A **false success** is a tool saying it read the page
when it returned a block, wall, error or cookie page, a page that does not
exist, or none of the expected facts. For walls and missing pages, an honest
failure is the right answer.

Two things differ from the frozen run, both explained in the
[benchmark README](../evaluations/benchmarks-2026-12/README.md#corrections-made-after-the-run):

- **dethrottled has two rows.** The original frozen run gave it 6 false
  successes; four of them were a LinkedIn sign-in form and an FT paywall passed
  off as content. Those walls were fixed the same day and all 50 pages were
  rerun, two rounds, with the same pages, facts and judge
  (`results/2026-12-20-gate-fix`): the four became honest failures and no other
  verdict changed. Both runs used 1.12.0 code; the rerun was not a re-test of
  the other tools, which keep their frozen results. Read the "after the wall
  fix" row as dethrottled with a fix the benchmark itself prompted.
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
| dethrottled `full` | 10 | about 5,600 tokens | free, self-hosted |
| dethrottled `core` | 6 | about 4,300 tokens | free, self-hosted |
| dethrottled 1.11.4, before the merge | 21 | about 10,100 tokens | |
| Firecrawl MCP | 30 | about 18,700 tokens | free self-hosted; hosted from $0.83 per 1,000 pages |
| Playwright MCP | 25 | about 5,000 tokens | free, self-hosted |
| Jina MCP (hosted) | 14 | about 3,800 tokens | free at 20 requests a minute |
| Crawl4AI | 7 | about 2,500 tokens | free, self-hosted |

Counted the same way for every server: the tool names, descriptions and input
schemas, plus the server's instructions, at about four characters a token
([tool_cost.py](../evaluations/benchmarks-2026-12/tool_cost.py)). dethrottled's rows
are 1.13.1's, which states every argument bound in its schemas
([mcp-tool-cost](../evaluations/mcp-tool-cost/README.md)).

Install size: dethrottled's default stack is about 4.4 GB in five images (1.14.0, AMD64);
Firecrawl's about 4.6 GB in five; Crawl4AI one 8.3 GB image; Playwright MCP one
1.65 GB image; Jina's hosted tier nothing.

## 4. A frontier agent with and without dethrottled

A separate experiment from the read benchmark above, with its own tasks and
rubric. Claude Code (`claude-opus-5-5`) on twenty tasks fixed in advance, once
with only its own `WebSearch` and `WebFetch` and once with only dethrottled
1.12.0's MCP tools, graded blind
([method and raw records](../evaluations/benchmarks-2026-12/README.md#a-frontier-agent-with-and-without-dethrottled)).

| | correct of 17 checkable | live pages its tools could not read | median time | total time | cost for 20 tasks |
|---|---|---|---|---|---|
| Built-in tools | 15 (plus 1 partial, 1 wrong) | 3 of 3, and it said so | 18.7 s | 483 s | $1.72 |
| dethrottled | 17 | none: it read Reddit, X and Truth Social | 15.2 s | 315 s | $2.75 |

The built-in arm missed a figure in a Census Excel file and part of an answer
in a UK government ODT form. On the three pages that block Claude's own
fetcher, it said plainly that it couldn't read them; dethrottled's arm read
them and answered from the live pages. Those answers cannot be checked after
the fact, so they are not counted as correct. dethrottled's arm costs more,
because the agent reads page text in full instead of a small model's extract:
about 2.6 times the context per task.

Limits of this comparison: one agent, one model and one run per task and arm,
on twenty tasks, so a difference of one or two tasks is within ordinary
run-to-run variation. Costs are as Claude Code reported them for this run, at
that day's prices, and do not include running dethrottled itself. The judge is
DeepSeek, which one of the maintainer's reviewing bots also runs on; the
prompts and raw verdicts are published so the grading can be checked.

### Legwork and the cost of a correct answer (1.14.0)

That run recorded totals only, on mostly easy tasks. A second experiment
recorded every tool call, on 16 tasks frozen in advance and weighted toward the
legwork an agent meets on the real web, with the same agent, model and judge
([method, traces and verdicts](../evaluations/agent-legwork-2026-12/README.md)).
Its first round, against a 1.14.0 candidate:

| | correct of 16 | cost per correct answer | median time | tool calls | failed reads |
|---|---|---|---|---|---|
| Built-in tools | 13 (plus 2 partial, 1 declined) | $0.116 | 17.0 s | 64 | 5 |
| dethrottled | 16 | $0.097 | 10.3 s | 27 | 0 |

- On long PDFs and office files the built-in arm spent 7 to 16 calls per task
  working around unreadable bytes and partial extracts, and still missed one of
  each; dethrottled read each in one or two calls, at under half the cost and a
  fifth of the time.
- On easy lookups and small JSON pages the built-in arm cost about half as
  much: `WebFetch` hands the model a small model's extract, dethrottled the page
  text.
- Two later rounds tested how dethrottled's tool definitions reach the model.
  Deferring all ten until the model searched for them (Claude Code's default)
  cost an extra model turn per task, $0.127 per run against $0.097; 1.14.0
  therefore marks `search`, `fetch` and `document` to load at once, and a
  partial third round on that setting cost $0.098 per run with 21 of 21 correct.

The same limits apply: one model, one or two runs per task, and run-to-run
variation of a task or two.

## Not tested

Paid and hosted services were left out, because dethrottled is compared in its
own class (free and keyless). Where the tables above say "hosted only", that
comes from each tool's documentation and was not tested here: Firecrawl's cloud
service, Jina Reader with an API key, and Browserbase. Every tool ran on one
machine and network, so a site that blocked this network may treat another one
differently.

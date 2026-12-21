# Agent legwork: what a correct answer costs, with and without dethrottled

21 December 2026. Claude Code (`claude-opus-5-5`, headless) answers 16 fixed
questions twice, once with only its own `WebSearch` and `WebFetch` and once with
only dethrottled's MCP tools. The [first agent comparison](../benchmarks-2026-12/README.md)
recorded totals only, on mostly easy tasks. This one records every tool call, so
it can say where each arm's tokens went, and its headline is the **cost of a
correct answer**, not of a run.

## Method

- **Tasks** ([tasks.json](tasks.json)) were frozen before any run, with
  references set by methods independent of both arms (official APIs, pdftotext,
  openpyxl, python-docx, a plain fetch). They weight the legwork an agent meets
  on the real web: a JavaScript app or API page (3), a bot-protected registry (1),
  deep facts in long PDFs (2), office files (2), long documentation pages (2),
  heavy news pages (2), and four easy lookups as the control.
- **Arms:** the same prompt and model. Built-in: `WebSearch` and `WebFetch`,
  no MCP servers. dethrottled: its MCP server over stdio from this checkout,
  against a 1.14.0 candidate API, with `WebSearch` and `WebFetch` disallowed.
- **Recorded** from Claude Code's `stream-json` output: the answer, each tool
  call with its input and result size, failed reads (a result naming a block,
  an HTTP error or an unreadable format), repeated calls, turns, tokens, cost
  (including the small model behind `WebFetch`) and wall time. Every run's full
  trace is in `results/*/traces/` (gzipped JSON lines). Where Claude Code named
  the local file a download was saved to, the maintainer's home folder reads
  `~/`; the four answers this touched were re-keyed in `judgements.jsonl`, and
  their grades are unchanged.
- **Judging:** the blind judge of the first comparison (DeepSeek through Ollama,
  tool names masked, each answer graded twice, the stricter grade kept).
- **Three rounds**, each a change to how dethrottled's tools reach the model:

| Round | dethrottled's tool definitions | Runs |
|---|---|---|
| 1 | All ten loaded up front (`--tools ""` also switched off Claude Code's tool search) | 16 tasks × 2 arms × 1 |
| 2 | All ten deferred until the model searches for them (Claude Code's default), search rows slimmed | 16 × 2 × 2 |
| 3 | `search`, `fetch` and `document` always loaded, the rest deferred: what 1.14.0 ships | stopped after 40 of 64 runs |

## Results

| Round | Arm | Correct | Partial | Declined | Cost per correct | Median time | Tool calls | Failed reads |
|---|---|---|---|---|---|---|---|---|
| 1 | Built-in | 13 of 16 | 2 | 1 | $0.116 | 17.0 s | 64 | 5 |
| 1 | dethrottled | 16 of 16 | 0 | 0 | $0.097 | 10.3 s | 27 | 0 |
| 2 | Built-in | 29 of 32 | 2 | 1 | $0.103 | 17.4 s | 131 | 8 |
| 2 | dethrottled | 30 of 32 | 2 | 0 | $0.136 | 11.5 s | 92 | 1 |
| 3 (partial) | Built-in | 16 of 19 | 1 | 2 | $0.111 | 14.9 s | 73 | 4 |
| 3 (partial) | dethrottled | 21 of 21 | 0 | 0 | $0.098 | 7.2 s | 32 | 0 |

Where the money goes, per task (round 1, cost and time):

| Category | Built-in | dethrottled |
|---|---|---|
| PDF, deep facts (2 tasks) | $0.50, 116 s, 23 calls | $0.22, 23 s, 2 calls |
| Office files (2) | $0.38, 125 s, 18 calls | $0.21, 23 s, 4 calls |
| Heavy news (2) | $0.16, 45 s, 6 calls, 2 failed | $0.19, 14 s, 2 calls |
| Bot-protected registry (1) | $0.04, 10 s, 1 failed | $0.08, 6 s |
| JavaScript apps and APIs (3) | $0.14 | $0.25 |
| Long documentation pages (2) | $0.11, one of two correct | $0.24, both correct |
| Easy lookups (4) | $0.17 | $0.37 |

- **On documents and heavy pages dethrottled is cheaper and much faster.** The
  built-in arm spent 7 to 16 calls on each PDF and office task, working around
  unreadable PDF bytes, partial extracts and spreadsheets, and still missed one
  of each. dethrottled read each in one or two calls.
- **On easy pages the built-in arm is about half the price.** `WebFetch` hands
  the model a small model's short extract; dethrottled hands it the page text,
  which costs more context but leaves nothing out. On lookups that is pure
  overhead.
- **Overall the two cost about the same per run** ($1.55 and $1.51 for round 1's
  16 tasks), so the cost of a *correct* answer favours dethrottled by the answers
  the built-in arm missed.

## What the rounds taught, and what changed in 1.14.0

- **Deferring every tool definition cost more, not less.** Round 2 cut the first
  turn from 12.7k to 6.2k tokens of context, but nearly every task needs `fetch`,
  so the model spent 1.28 extra tool-search calls per run loading it; context per
  run stayed the same (38.4k against 39.4k tokens) and cost per run rose from
  $0.097 to $0.127. 1.14.0 marks `search`, `fetch` and `document`
  `anthropic/alwaysLoad`; round 3 made no tool-search calls and cost $0.098 per run.
- **Search rows were mostly empty fields.** MCP search rows now leave out empty
  fields and the per-engine attempt log: 38–43% fewer characters for the same
  results (`diagnostics=true` keeps everything). None of these tasks called
  search, so the rounds do not measure it.
- **A continuation read repeated the first read's excerpts** (about 2,100
  characters on the ONS spreadsheet); fixed.

## Limits

- One agent and one model, 16 tasks, one or two runs per task and arm: a
  difference of one or two answers is within run-to-run variation. Round 3 was
  stopped early and covers 40 runs.
- The judge is strict: both of dethrottled's round 2 partials (the Independent
  article) give both reference facts plus a third claim that the article does
  state. The grades are kept as recorded.
- Costs are as Claude Code reported them on the day, and exclude running
  dethrottled itself (self-hosted, no fees). Live pages changed between rounds.
- Round 3's later runs used a search-row rule that keeps `date_engines`; it
  affects only `search`, which these tasks did not call.

```sh
python3 agent_legwork.py run --out results/DATE --runs 2
python3 agent_legwork.py judge --out results/DATE
python3 agent_legwork.py score --out results/DATE
```

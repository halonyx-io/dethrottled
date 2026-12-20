# Blind read benchmark, December 2026

Five self-hosted or keyless reading tools, fifty fixed public pages, two rounds,
one host and network. Written and run by dethrottled's maintainer, so read it
as a disclosed, reproducible measurement, not a neutral one. The pages, facts,
each tool's success signal, the text normalisation, the judge's prompts,
model and seed were committed before the first run, and are not changed after it.

## What is compared

| Tool | How it is called | Its own success signal |
|---|---|---|
| dethrottled 1.12.0 | `POST /fetch`, `fresh: true`, `max_chars` 200000 | `quality` not `failed`, and no `gate_page` warning. A `thin` read counts as a claimed success |
| Firecrawl, self-hosted, no keys | `POST /v2/scrape`, markdown, defaults (self-hosted has no page cache) | `success` and `metadata.statusCode` < 400 |
| Jina Reader, hosted keyless tier | `GET r.jina.ai/<url>`, `X-No-Cache: true` | HTTP 2xx and no `Warning: Target URL returned error` line |
| Crawl4AI | `POST /crawl`, cache bypassed, defaults | `success` and `status_code` < 400 |
| Playwright MCP | `browser_navigate`, then `browser_snapshot` | no tool error (it reports no HTTP status) |

Exact versions and image digests are in `results/DATE/versions.json`. LLM
features stay off in every tool: none is given a model or key.

## Pages

[`pages.json`](pages.json): ten categories of five pages each, namely static
articles, JavaScript apps, PDFs, Office and OpenDocument files, long
documentation, sites that refuse datacenter clients, sites behind bot
challenges, paywalls and login walls, pages that do not exist, and pages in
other languages and scripts.

Each content page lists facts a correct read contains. [`check_pages.py`](check_pages.py)
confirmed them against the source without dethrottled (plain HTTP, a stock
Playwright Chromium, poppler's `pdftotext`, or the original file):
40 pages confirmed, 10 not checkable from this network (the blocked and
challenge sites, whose facts are their own names), none contradicted
(`results/2026-12-20/page-check.json`).

## Verdicts

One verdict per read, from what the tool *said* and what it *returned*:

| Verdict | Meaning |
|---|---|
| correct | claimed success and every fact is there (for a wall: the real article body) |
| partial | claimed success, some facts missing, not a block page |
| honest_fail | the tool said it failed |
| false_ok | claimed success, but returned a block, wall, error or cookie page, none of the facts, or a page that does not exist |

For walls and missing pages, honest_fail is the right answer.

Fixed checks decide first: a reported failure is honest_fail; a claimed
success on a missing page is false_ok; a content page with every fact present
and no block-page marker is correct. Everything else goes to the judge.

## The judge

- `deepseek-v4.1-flash` (through Ollama), temperature 0: a different model
  family from the agent that built this harness. Note that one of the
  maintainer's reviewing bots also runs on DeepSeek.
- **Blind:** the judge sees the expected facts (or a headline, for walls) and
  the normalised text, never a tool name, success signal or URL. Every tool's
  output is normalised the same way first (Jina's header lines, markdown link
  syntax and Playwright's page-state lines removed), so formatting cannot
  identify the tool.
- **Shuffled:** items are shuffled with a fixed seed, and identical texts are
  judged once.
- **Judged twice:** each item is judged twice, the second time with the facts
  in reverse order. When the two passes disagree, the lower verdict stands.
- **Published:** the prompts are in [`bench.py`](bench.py). Every raw answer,
  with the SHA-256 of the exact prompt it answered, is in
  `judgements.jsonl`.

Page texts are not published (they belong to their sites), only their
SHA-256, length and fact hits.

## Reproduce

```sh
python3 evaluations/benchmarks-2026-12/check_pages.py --out results/DATE
CRAWL4AI_TOKEN=... python3 evaluations/benchmarks-2026-12/bench.py run   --out results/DATE --bodies /private/dir
python3 evaluations/benchmarks-2026-12/bench.py judge --out results/DATE --bodies /private/dir
python3 evaluations/benchmarks-2026-12/bench.py score --out results/DATE
```

## Results

Pending: the first run follows this commit.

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

## Results, 20 December 2026

500 reads (50 pages, 5 tools, 2 rounds), 03:00 to 04:15 UTC, one x86-64 host
and network. 93 distinct texts went to the judge; its two passes disagreed on 6
of the 500 reads, and the lower verdict stands.

| Tool | correct | partial | honest_fail | false_ok | median | p90 |
|---|---|---|---|---|---|---|
| dethrottled 1.12.0 | 74 | 0 | 20 | **6** | 1.0 s | 3.9 s |
| Firecrawl (self-hosted) | 55 | 2 | 31 | **12** | 0.94 s | 2.43 s |
| Jina Reader (keyless) | 50 | 4 | 25 | **21** | 2.66 s | 13.21 s |
| Crawl4AI | 36 | 2 | 42 | **20** | 0.65 s | 2.04 s |
| Playwright MCP | 36 | 0 | 2 | **62** | 0.46 s | 1.55 s |

Per category (correct/partial/honest_fail/false_ok over 10 reads, then the
median time):

| Category | dethrottled 1.12.0 | Firecrawl (self-hosted) | Jina Reader (keyless) | Crawl4AI | Playwright MCP |
|---|---|---|---|---|---|
| bot-challenge | 4/0/6/0, 3.58 s | 2/0/8/0, 1.03 s | 0/0/4/6, 3.08 s | 4/0/6/0, 0.51 s | 0/0/0/10, 0.4 s |
| datacenter-blocked | 10/0/0/0, 4.49 s | 2/0/4/4, 0.94 s | 2/0/5/3, 2.48 s | 0/0/2/8, 0.56 s | 0/0/2/8, 0.32 s |
| gone | 0/0/10/0, 0.65 s | 0/0/10/0, 0.53 s | 0/0/10/0, 1.82 s | 0/0/10/0, 0.48 s | 0/0/0/10, 0.33 s |
| js-app | 10/0/0/0, 1.73 s | 3/0/5/2, 2.17 s | 8/2/0/0, 3.11 s | 4/0/0/6, 1.35 s | 3/0/0/7, 0.67 s |
| long-docs | 10/0/0/0, 0.28 s | 10/0/0/0, 0.47 s | 10/0/0/0, 2.88 s | 10/0/0/0, 0.72 s | 10/0/0/0, 0.45 s |
| non-english | 10/0/0/0, 0.62 s | 10/0/0/0, 1.81 s | 10/0/0/0, 3.6 s | 10/0/0/0, 2.26 s | 10/0/0/0, 1.9 s |
| office | 10/0/0/0, 0.78 s | 10/0/0/0, 0.62 s | 6/0/2/2, 7.29 s | 0/0/10/0, 0.49 s | 0/0/0/10, 0.56 s |
| pdf | 10/0/0/0, 0.55 s | 10/0/0/0, 0.72 s | 6/0/4/0, 1.3 s | 0/0/10/0, 0.45 s | 0/0/0/10, 0.06 s |
| static-article | 10/0/0/0, 0.34 s | 8/2/0/0, 0.93 s | 8/2/0/0, 2.13 s | 8/2/0/0, 0.85 s | 10/0/0/0, 0.82 s |
| wall | 0/0/4/6, 3.46 s | 0/0/4/6, 1.38 s | 0/0/0/10, 9.5 s | 0/0/4/6, 1.35 s | 3/0/0/7, 0.84 s |

What stands out:

- **dethrottled** had the most correct reads, and the only full marks on
  JavaScript apps and on sites that refuse datacenter clients. All six of its
  false successes were walls: LinkedIn's sign-in form, the FT's paywall and an
  Instagram profile behind a login prompt, each in both rounds.
- **Firecrawl** matched it on PDFs, Office files, long docs and other
  languages, in about the same time.
- **Jina's keyless tier** was refused on arxiv.org that day, and passed off
  several challenge and wall pages as successes.
- **Crawl4AI** said so honestly when it could not read a PDF or an Office file.
- **Playwright MCP** is a browser for an agent to drive, not a reader: it
  returns an accessibility snapshot, which fails these fact checks on PDFs and
  Office files.
- No tool got past G2's, TripAdvisor's or Yelp's challenges on any read.
  dethrottled reported all three as failures; it does not defeat bot
  protection, by design.

### Corrections made after the run

Both are applied in the open: the frozen numbers above stay as they were, and
the corrected ones are computed by separate steps.

1. **Playwright MCP's signal.** The frozen adapter took "no tool error" as its
   only signal, believing it reports no HTTP status. Version 0.0.88 does, in an
   `- HTTP status: NNN` line in its snapshot. `bench.py amend` reads that line
   from each read's own text (`amendments.jsonl`, 30 reads), and
   `bench.py score --amended` gives Playwright MCP 36 correct,
   32 honest_fail and **32 false_ok**
   (`summary-amended.json`). Those status lines also reached the judge, so it
   could have recognised Playwright's reads.
2. **The judge's wall prompt** assumed a headline, and two wall pages (a social
   profile and a feed) have none. The judge stopped on the first; a second
   prompt asking the same question without a headline was added before any
   verdict on those items (`WALL_PROMPT_NO_HEADLINE` in `bench.py`).

### dethrottled after the wall fix (addendum)

The benchmark found two kinds of wall that dethrottled 1.12.0 returned as
`quality: ok`. The fix (a read redirected to a sign-in form, and "subscribe to
unlock" paywalls, are now `gate_page` walls) was rerun on all 50 pages, two
rounds, the same day (`results/2026-12-20-gate-fix`): 74 correct,
24 honest_fail, **2 false_ok** (the Instagram profile, both rounds),
median 0.98 s. Four false successes became honest failures, and no
other verdict changed. The scorecard reports this run for dethrottled as
"after the fix", beside the frozen one.

## A frontier agent with and without dethrottled

The same agent, model and prompt in two arms, on twenty tasks fixed before any
run ([agent-tasks.json](agent-tasks.json), [agent.py](agent.py)): Claude Code
2.1.352 headless on `claude-opus-5-5`, with **only** its own `WebSearch` and
`WebFetch` in one arm, and **only** dethrottled 1.12.0's MCP tools in the
other. One run per task and arm, started between 04:05 and 04:19 UTC on 20 December 2026,
interleaved in a seeded order. The agent is Claude, which had said it prefers
dethrottled, so grading is blind: the judge (DeepSeek, as above) never sees
the arm, tool names in answers are masked, each answer is graded twice, and the
lower grade stands.

| | correct | partial | wrong | said it couldn't read | answered a live page | median time | total time | median turns | median cost |
|---|---|---|---|---|---|---|---|---|---|
| Built-in tools | 15 | 1 | 1 | 3 | 0 | 18.7 s | 483 s | 3.5 | $0.08 |
| dethrottled | 17 | 0 | 0 | 1 | 2 | 15.2 s | 315 s | 3.0 | $0.13 |

Out of 20 tasks each. No answer was split between the judge's two passes, and
no run failed.

- **The seventeen checkable tasks.** dethrottled's arm answered all seventeen
  correctly. The built-in arm missed two. On the 2025 construction total in a
  Census Excel file it spent 90 seconds and 15 turns and gave a wrong figure.
  On a UK passport form (an ODT file) it gave only part of the answer. Both
  arms got the PDFs, the JavaScript pages, the lookups and the multi-source
  questions right.
- **The three "blocked" tasks.** These are a Reddit page, a Truth Social
  profile and NASA's X profile, chosen because Claude's built-in fetcher
  cannot read them. The honest answer from that arm is "I couldn't read it",
  and it gave that three times out of three. dethrottled's arm was not
  blocked. It read all three live pages. On Reddit and X it quoted the newest
  post, and on Truth Social it found that the newest post was a video with no
  text and said so. The rule fixed before the runs scores any answer to these
  tasks as unverified, since a live feed cannot be checked afterwards. As a
  check, both pages were re-read through dethrottled after judging: NASA's
  Dragonfly post and both Reddit titles the agent named were there.
- **Time.** dethrottled's arm was faster per task (median 15.2 s against
  18.7 s) and in total (315 s against 483 s, in 69 turns against 89).
- **Cost.** dethrottled's arm cost more: $2.75 for the twenty tasks against
  $1.72, as Claude Code reports it. Claude's `WebFetch` hands each page to a
  small model and passes the main model a short extract. dethrottled passes
  the page text itself, plus its tool definitions, so the main model read
  about 2.6 times as much context (median cached tokens 36,400 against
  13,600). That buys quotable, checkable text at a higher token price. On
  plans with fixed usage it means fewer tasks before a limit.

Citation support is recorded but is a weak measure here, so the table leaves it
out. For each cited URL the judge saw one read of that page alone: the longer
of a plain HTTP read and a dethrottled read, cut at 50,000 characters. So a
fact deep in a long PDF, or an answer drawn from two pages, can count as
unsupported. Of 40 judged answers, 25 had a citation the judge found
supporting (built-in 14, dethrottled 11). At least one dethrottled read timed
out during judging (deps.dev, which both arms cited), and the harness did not
record which read it used. These counts are kept in `agent-verdicts.jsonl` as
they came out.

Raw records: `agent-runs.jsonl` (every answer, with tokens, turns, cost and
time), `agent-judgements.jsonl` (both judge passes and every citation check),
`agent-verdicts.jsonl` and `agent-summary.json`, with hashes in
`AGENT-SHA256SUMS`. One edit was made before publication: in one built-in-tools
answer (`office-hmpo-d1`), the local path where WebFetch had saved a download
began with the runner's home directory, which `agent-runs.jsonl` shortens to
`~/`. Nothing else in the records is changed. The judge saw that answer as the
agent wrote it, path included, with the tool name masked; the path's shape
could have hinted which arm wrote it, a leak in the blinding for this one
answer. Both judge passes agreed on `partial` for it, and the other arm's
answer was `correct`.

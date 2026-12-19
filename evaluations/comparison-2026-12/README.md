# Same pages, same host, same hour

What four keyless or self-hosted tools return for five fixed public pages, and
whether each tool's own success signal can be trusted. Written and run by
dethrottled's maintainer, so read it as a disclosed, reproducible snapshot, not
a neutral benchmark: the pages, expected phrases and block-page markers were
fixed in `compare.py` before the first run, and nothing was changed afterwards.

## Method

One request per page and tool, no retries, two full rounds two minutes apart on
one x86-64 host and network, 19 December 2026 (06:44–06:48 UTC). Each tool ran
with its documented defaults:

| Tool | Version measured | How it was called |
|---|---|---|
| dethrottled | 1.11.3 | `POST /fetch` with `fresh: true` |
| Jina Reader | hosted `r.jina.ai`, keyless tier | `GET r.jina.ai/<url>`, plain text |
| Crawl4AI | 0.9.6 (`unclecode/crawl4ai:0.9.6`) | `POST /crawl`, default configuration |
| Playwright MCP | 0.0.88 (`mcr.microsoft.com/playwright/mcp`, digest in `summary.json`) | `browser_navigate`, then `browser_snapshot` |

Each answer is classified from what the tool *said* (its own success signal) and
what it *returned* (expected phrases found, block-page markers):

| Verdict | Meaning |
|---|---|
| correct | reported success, all expected text present |
| partial | reported success, some expected text missing, no block page |
| honest_fail | the tool reported failure |
| false_ok | reported success, but returned a block page or none of the expected text |

Bodies are not published, only their length, phrase hits and SHA-256.
`verify.py` checks the hashes, re-derives every verdict and recomputes the
summaries.

```sh
CRAWL4AI_TOKEN=... python3 evaluations/comparison-2026-12/compare.py --out evaluations/comparison-2026-12/results/DATE
python3 evaluations/comparison-2026-12/verify.py evaluations/comparison-2026-12/results/DATE
```

Crawl4AI 0.9.6 serves its API outside the container only with a token
(`CRAWL4AI_API_TOKEN`); a throwaway token was used. Nothing here gets past bot
protection, and no tool was configured to try.

## Results

Verdicts for round one / round two.

| Page | dethrottled | Jina Reader | Crawl4AI | Playwright MCP |
|---|---|---|---|---|
| JavaScript-rendered list (`quotes.toscrape.com/js`) | correct / correct | correct / correct | correct / correct | correct / correct |
| arXiv PDF | correct / correct | correct / correct | honest_fail / honest_fail | false_ok / false_ok |
| Long docs page (Python asyncio) | correct / correct | correct / correct | correct / correct | correct / correct |
| Reddit, which blocks many datacenter addresses | correct / correct | false_ok / false_ok | partial / correct | false_ok / false_ok |
| G2 reviews, behind a DataDome challenge | honest_fail / honest_fail | false_ok / false_ok | honest_fail / honest_fail | false_ok / false_ok |
| **Totals (10 answers)** | **8 correct, 2 honest failures** | 6 correct, 4 false_ok | 5 correct, 1 partial, 4 honest failures | 4 correct, 6 false_ok |

What it shows, and what it does not:

- **Every tool reads ordinary pages.** All four read the JavaScript page and the
  long docs page correctly both times.
- **dethrottled never reported a block page as a success.** It read Reddit through
  its render step (a real Chrome running the page's own JavaScript, as any
  browser does) and reported G2's challenge as `blocked`.
- **Jina Reader returned block pages with HTTP 200**: Reddit's "You've been
  blocked by network security" and G2's challenge page.
- **Crawl4AI was the most cautious**: it reported G2 as "Blocked by anti-bot
  protection: DataDome captcha". It also refused the arXiv PDF with the same
  anti-bot message ("Structural: minimal_text"), a misdiagnosis: Crawl4AI reads
  PDFs only with its PDF strategy selected, which defaults do not do. Its first
  Reddit answer was 521 characters; the second, a minute later, was the full page.
- **Playwright MCP is browser control, not a reader**, so `false_ok` means
  something milder there: its navigation succeeded and it showed what the browser
  saw (a challenge, or an empty PDF viewer), without claiming that was the page.
  An agent has to notice that itself.
- **dethrottled was slower** on the pages that needed a browser or a PDF reader:
  3.6–4.7 s against 0.1–1.8 s for the others in round two. Its answers carry
  quality, provenance and failure kinds, which costs time. (Jina took 15 s to
  return G2's challenge page.)
- **Five pages and two rounds is a snapshot.** Live sites change from minute to
  minute, as Crawl4AI's two Reddit answers show. A different page set would give
  different numbers.

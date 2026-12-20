# Speed without regression (1.12.0)

Where a dethrottled read spends its time, and which changes made it faster
without making any result worse. Measured on one AMD64 machine (8 cores, 16
threads, 30 GB) between 19 and 20 December 2026 against live sites.

## The rule

A change was kept only if, on every page of a fixed set and in every round:

- the verdict (correct, partial, honest failure, ...) and the expected-fact hits
  were equal or better than the control;
- it added no `failed`, `thin` or `suspect` result and no new failure kind;
- the full test suite, the browser-worker tests and ruff passed.

Each A/B run alternates the two arms in a seeded random order per page, with
`cache_mode: bypass`, in one window. `ab.py gate` applies the rule to the raw
records; `ab.py vet` checks a page set's facts once before any A/B run. Rejected
changes are recorded below with their numbers.

## Page sets

- `pages.json`: 38 pages in 14 categories (docs, long docs, articles, PDFs,
  office files, JS apps, official site APIs, non-English, bot challenges, gone
  pages, a wall, a feed) and 20 search queries. Facts were fixed before any
  candidate was measured; four were corrected after the vet against 1.11.4 and
  before any A/B run (the file's note says which and why).
- `render-pages.json`: 27 pages that go through the browser (JS apps, rendered
  docs, news hubs, the hosts `sites.py` starts at the renderer), none fetched by
  an earlier run here. Vetted once through the production API; version 2 added
  `quotes-scroll` before the scroll A/B.

## 1. 1.11.4 against 1.12.0 (`results/2026-12-20-1.12.0/`)

Two API containers on the same stack and browser worker, two rounds, all 38
pages and 20 queries. The gate passed: the same verdicts on both (68 correct,
4 honest failures, 4 failed on both arms: the bot-challenge pages G2 and
Crunchbase, which both versions fail as `blocked`).

| | 1.11.4 | 1.12.0 |
|---|---|---|
| Fetch median | 965 ms | 772 ms |
| Fetch p90 | 5,804 ms | 3,019 ms |
| Fetch total, 76 reads | 234.9 s | 123.3 s |
| Search median | 763 ms | 924 ms |

The fetch gain is almost all PDFs and long pages (section 2 and 3): the
attention paper 8.0 s to 0.4 s, BERT 8.1 s to 0.5 s, RFC 9110's 194-page PDF
40.6 s to 1.7 s, French Wikipedia's Paris article 2.2 s to 1.3 s. The 1.12.0
image measured here predates the fixes in sections 4 to 6.

Search code did not change. The median paired difference is 35 ms, the large
gaps do not repeat between rounds (DuckDB 650 to 2,220 ms in round 1, 580 to
691 ms in round 2), and whichever arm queried first was slower in 25 of 40
pairs: connection warm-up and engine variance, not a regression.

## 2. PDFs: PDFium instead of PyMuPDF (`pdf_bench.py`, `results/2026-12-20-pdf.json`)

Five PDFs: arXiv 1706.03762v7 (attention), arXiv 1810.04805v2 (BERT), the
IRS's `f1040.pdf`, the Federal Reserve's FOMC minutes of 7 November 2024
(`fomcminutes20241107.pdf`) and RFC 9110 from rfc-editor.org; SHA-256 of each
file and reference are in the record. The reference for RFC 9110 is the
IETF's plain-text RFC; for the others it is the Docling conversion made by the
1.11.4 layout worker, so the scores measure agreement with Docling, which is
not redistributed here. Order is the share of the reference's 6-word shingles
found contiguous in the candidate; tables are cell recall and row integrity
against the reference's table rows (method in `pdf_bench.py`).

| Document | Pages | Order, PDFium / PyMuPDF | Tables, PDFium / PyMuPDF | Text time | Table time |
|---|---|---|---|---|---|
| Attention Is All You Need | 15 | 0.914 / 0.917 | 1.00, 1.00 / 0.54, 0.13 | 0.11 / 0.24 s | 0.14 / 3.87 s |
| BERT | 16 | 0.760 / 0.327 | 1.00, 0.97 / 0.29, 0.11 | 0.20 / 0.36 s | 0.24 / 4.58 s |
| IRS Form 1040 | 2 | 0.732 / 0.582 | | 0.03 / 0.11 s | 0.07 / 2.20 s |
| FOMC minutes, Nov 2024 | 17 | 0.973 / 0.973 | | 0.05 / 0.26 s | 0.06 / 2.94 s |
| RFC 9110 | 194 | 0.950 / 0.984 | | 0.73 / 2.63 s | 0.81 / 39.50 s |

RFC 9110 is a small, real loss in order: reference labels land on their own
lines and the index reads column-wise. Unruled tables are not detected by
either reader. PyMuPDF and EbookLib (both AGPL) left the API process; the
layout worker (Docling, about 3 GB, 14 s for one page) was removed.

## 3. Long pages: fast extractors first (`results/2026-12-20-extract-big-pages.txt`)

On 20 saved pages, extraction under 350 KB took 1 to 240 ms; on 1 to 3 MB
pages it took 0.36 to 1.26 s, three quarters of it trafilatura, a quarter of
that its metadata pass. Pages of 1 MB or more now try resiliparse and
selectolax first and keep trafilatura's metadata (computed once per page and
thread). Text, title, date, author, tier and page metadata were identical on
all 40 saved pages; total extraction time 4.62 s to 3.33 s (French Wikipedia's
Paris 1,252 to 618 ms, German Berlin 580 to 278 ms, Turing 356 to 178 ms).

Rejected: dropping trafilatura's metadata pass. It would have changed the
title on 14 of 20 pages and lost the only date on 5.

## 4. Shells: when the browser is worth its time

A page whose direct read is short and wrapped in heavy markup is treated as a
script shell and sent to the browser. MDN's status pages (814 characters of
article inside 209 KB of navigation) were rendered for 2.8 s to get the same
article back, twice over: the shell rule, and the read planner's
`navigation_only` label, which measured link density over the whole page.

Fixed: a page whose own `<main>` or `<article>` arrived with its text, and
whose read holds most of that text and its words, is not a shell; and
`navigation_only` is judged on the links inside the main content when the page
marks one. MDN's 418 page is now read directly in 78 ms. On the 73-URL shell
corpus (`results/2026-12-20-shell-corpus-urls.tsv`) and live, Airbnb, Vercel,
NSE, Bluesky, Etsy and itch.io still render.

How the corpus was judged matters, and the first method was wrong. Its offline
ground truth (`results/2026-12-20-shell-corpus-offline.txt`) re-extracted the
rendered HTML with the page extractor, and flagged AP's hub, Merriam-Webster,
the Python library index and Tailwind's docs as rendered for nothing. Live, the
browser tier's own DOM reader returned far more on every one of them
(Tailwind 5.4 K against a 1.4 K shell, Merriam-Webster 4.8 to 6.4 K against 1 K,
AP and the Python index 8 K). A shell benchmark has to compare against what
the browser tier returns, not an offline re-extraction.

Rejected: learning per site that its shells render to the same text (a waymark
that would have trusted the cheap read after three such renders). It worked as
designed, and live it never fired: every shell checked gained from the
browser. No measured benefit, so it was removed.

Not changed: Steam, BBC's technology page and a Substack post stop at the
direct read while the browser adds bundles, more headlines or comments. Their
own content is in the direct read, and rendering every page over 600
characters to catch listings would slow every read.

## 5. Page dates

- French Wikipedia's Paris article is 3.2 MB and Wikipedia puts its JSON-LD at
  the end; the metadata reader parsed the first 2 MB only, so a guess stood in
  for the declared date. JSON-LD past the parse window is now read (any long
  Wikipedia article was affected).
- RFC 9110 was dated 1998-04-01, a date htmldate took from RFC 2324 in the
  reference list. The RFC declares its own date as `<time class="published"
  datetime="2022-06">`, which now counts as declared (after meta tags and
  JSON-LD), and month-precision dates parse for age arithmetic.

Only those two of the 20 saved pages changed date.

## 6. OCR: one Tesseract run per English image

The EPUB in the page set took 2.7 s for a 0.1 s download: 2.5 s of it was
Tesseract reading the book's cover. The image reader asked `ocr._choose` for
the language, which runs a full English read as its probe, then threw the
probe away and read the image again for word confidences. The probe now runs
in the TSV form the image reader needs, exactly as its own read did, and is
reused:

| Image | Before | After | Text and confidence |
|---|---|---|---|
| EPUB cover (Frankenstein) | 2.45 s | 1.81 s | identical |
| Scanned table page | 1.26 s | 0.95 s | identical |
| English text card | 0.60 s | 0.32 s | identical |
| French text card | 0.56 s | 0.33 s | identical |

Rejected on the way: a probe with `--dpi 300` (as the PDF path uses) was as
fast but changed the text, losing two of five lines on the cover while gaining
three rows on the scan. Mixed accuracy is not a speed change.

## 7. The browser worker (`results/2026-12-20-render-*/`)

`render_delay` used to be a fixed sleep before the network settle; it is now a
floor that runs alongside it, and the worker reports per-phase timings on the
render attempt (`acquisition_attempts[].render_browser.phases`). Against the
1.11.4 worker over 26 render pages and three rounds: 78 of 78 correct against
77 of 78, and no speed change (median per-page ratio 1.01). It is kept for the
phase timings; no speed gain is claimed.

The phases, over 22 rendered pages: navigation 17.2 s in total, settling
27.4 s, scrolling 29.5 s. Thirteen pages spent exactly one 0.6 s scroll round
finding nothing; pages that really grow spent 2 to 6 s (itch.io, IMDb, NSE,
Bluesky).

Rejected, twice: a shorter scroll.

- First version (`results/2026-12-20-render-scroll/`): a round ended as soon
  as the page grew, and the first scroll ended early if it started no request
  within 0.3 s. Total time 312 s to 288 s, scroll time 90 s to 70 s, the
  infinite-scroll quotes page 9.3 s to 4.3 s with the same text, and the gate
  passed (81 of 81 correct against 79). But Vercel's templates returned 3,784
  characters instead of 5,122 in two rounds of three: the next scroll began
  while a batch was still landing, its loader asked for nothing within 0.3 s,
  and scrolling stopped a batch short. Facts still hit, so the gate passed it;
  a content loss is a regression all the same.
- Second version (`results/2026-12-20-render-scroll2/`): the quiet rule only
  before any growth, and a growing round waited for its batch to land. No
  speed left (283 s against 266 s; quotes 9.5 s against 9.3 s, since pages
  keep changing while images load), and the gate failed: itch.io was refused
  once and Mastodon returned 1.7 K instead of 18 K characters in two rounds.
  Site variance may explain both, but nothing gained could outweigh them.

Scrolling is unchanged from 1.11.4: the speed came from ending rounds early,
which is exactly what lost content. Not tried: a shorter text-stable window in
the network settle (it decides only 7 of 22 pages).

## 8. Site readers (`results/2026-12-20-site-readers.txt`)

About 40 sites agents read often were each read once on live 1.11.4. Those the
ladder read slowly, behind a wall or mostly as menus got an official keyless
API reader in `sites.py`; those plain HTTP already read in 30 to 1,700 ms did
not. On the same stack minutes later, the readers took Bluesky from 8.5 s to
0.3 s, Mastodon from 4.7 to 1.1 s, crates.io 4.3 to 1.0, GitHub issues and pull
requests 3.8 to 0.5-1.0, GitLab 4.5 to 0.9, Bitbucket 5.3 to 0.8, RubyGems 4.6
to 0.03, bioRxiv 8.0 to 0.8 and Semantic Scholar 9.7 to 0.6. Internet Archive
books arrive as their full text (300-400 KB) instead of a thin 1.2 KB page.

Reddit, Truth Social and Open Library refused this network and an unrelated
one the same hour; their readers stay and fall back to the ladder, and a
refused endpoint rests for 15 minutes so it costs one call. X's oEmbed
endpoint now answers 402 Payment Required, so X has no reader.

## 9. EPUB images (`results/2026-12-20-epub-images.txt`)

An EPUB's images are now read in reading order, after their chapter's text. The
cover and glyph-sized images are skipped, real alt text is used instead of OCR,
a chapter that is only an image (a scanned or comic page) always keeps its OCR,
and any other image's OCR is kept only if it adds real words. Small images are
OCR'd several at a time, one Tesseract thread each. Alice went from 1.7 s to
0.36 s (no cover OCR), Einstein's Relativity from 2.6 s partial to 2.3 s
complete (61 images), Euclid from 5.2 s partial to 11.9 s complete (639
images), with 18 equations from their alt text that the old reader dropped. A
pixel test for "holds text" was tried and rejected: it could not tell text
figures from diagrams on these books.

## Running it

```sh
python3 evaluations/speed-2026-12/ab.py start base dethrottled-api:1.11.4 18801
python3 evaluations/speed-2026-12/ab.py start cand dethrottled-api:1.12.0 18802
python3 evaluations/speed-2026-12/ab.py run --arm base=http://127.0.0.1:18801 \
    --arm cand=http://127.0.0.1:18802 --rounds 2 --out results/NEW
python3 evaluations/speed-2026-12/ab.py gate results/NEW
python3 evaluations/speed-2026-12/ab.py stop base && python3 evaluations/speed-2026-12/ab.py stop cand
```

A browser-worker comparison adds `start-browser NAME IMAGE` and `--browser
http://speed-ab-NAME:19888` on an arm, and `--set render-pages.json` before the
command. Containers copy the live stack's settings and join its network; each
has its own data volume, removed by `stop`.

# API efficiency, 19 December 2026 (1.11.3)

Three measurements on one x86-64 host (8 cores, 16 threads, 30.8 GiB), beside the
running stack, the afternoon of 19 December 2026. Method and reruns:
[README.md](../../README.md). Raw samples, per-run summaries and hashes are in
`results/`; `verify.py` recomputes every figure below.

Each run fires the same burst (five concurrent `/search-and-fetch`, limit 8,
`fresh`, plus one `/research`) with new queries, so it reads different live pages
every time. Two runs of one configuration therefore differ by far more than most
settings do: medians of two runs show large effects only. Latency in particular
follows the pages a query happens to reach. No configuration here can make a
request slower, and none is judged on latency.

## Seven configurations (two rounds, alternating)

Medians of two runs. CPU is the container's CPU-seconds from the burst until
quiet; tail is seconds of CPU after the last answer; memory is anonymous memory.

| Configuration | CPU-s | Tail s | Idle MiB | Peak MiB | +300 s MiB |
|---|---|---|---|---|---|
| baseline (1.11.3 defaults) | 240 | 38 | 1217 | 1804 | 1804 |
| ONNX thread pools not spinning | 249 | 49 | 1213 | 1912 | 1912 |
| reranker on 4 threads (default 8) | 403 | 43 | 1213 | 1915 | 1878 |
| reranker off | 275 | 55 | **925** | 1473 | 1473 |
| background corpus indexing off | **173** | **13** | 1215 | 1806 | 1742 |
| ONNX arena shrinkage, no memory pattern | 281 | 62 | 1208 | 1615 | 1523 |
| **Light** (no reranker, indexing, E5 or Tor) | 182 | 11 | **235** | **638** | **531** |

What it shows:

- **The work after the answer is corpus indexing.** With indexing off the tail
  fell from 15–61 s to 10–15 s and CPU by about a quarter. The indexer embeds up
  to 32 passages a page (96 for long pages) with MiniLM and multilingual E5 after
  each read. It is not spare research reads, as first supposed.
- **The reranker costs about 290 MiB of resident memory** whenever it is loaded,
  in every run. Whether it earns that is a quality question, measured separately.
- **Light idles at 235 MiB instead of about 1.2 GiB** in the API container, and
  peaks near 600 MiB instead of about 1.8 GiB.
- **Neither ONNX option helps.** Not spinning saved no CPU; arena shrinkage used
  more CPU, and its memory figures sit inside the run-to-run spread. Neither is
  adopted.
- **Peak cores (up to 14 in single runs) follow the pages read**, not any
  setting: the four-thread reranker had the highest peaks and the most CPU.

One request of 84 failed, in the first Light run: see "A slow download", below.

## Does memory come back? (two rounds)

In every configuration above, memory five minutes after the burst was still at
its peak. If that were freed memory glibc had not returned to the system, an
arena limit or `malloc_trim` would release it.

| Configuration | CPU-s | Idle MiB | Peak MiB | +300 s MiB |
|---|---|---|---|---|
| baseline | 216 | 1212 | 1796 | 1793 |
| `MALLOC_ARENA_MAX=2` | 256 | 1214 | 1832 | 1832 |
| `malloc_trim(0)` every 30 s | 309 | 1215 | 1748 | 1735 |

Neither returns it. The memory is still in use, by the loaded models and the
process's own bounded caches, not stranded by the allocator. Neither option is
adopted. The way to a smaller footprint is to load less: Light.

## A whole Light stack, freshly started

`light_stack.py` started the four Light services with Guided Setup's own Light
override, empty volumes and no local settings, then read three searches' pages
and a PDF (all four succeeded).

| Container | Idle MiB | 5 min after reads MiB |
|---|---|---|
| browser worker (`dnb`) | 773 | 1268 |
| search (`searxng`) | 171 | 189 |
| API (`dethrottled`) | 91 | 515 |
| format worker | 39 | 39 |
| **total** | **1074** | **2011** |

So a new Light install idles at about 1.1 GB, most of it the browser, and holds
about 2 GB after use.

## A slow download (a bug, fixed in 1.11.4)

Both failed requests (2 of 120) were the same query subject, and the read
reproduced on the live service: one `/search-and-fetch` took 5 min 12 s. One row,
a 1.8 MB PDF served at 5–10 KB/s, took 311 s in the direct step against a 25 s
page budget. The budget was checked only between steps, and a per-read timeout
never fires while bytes keep arriving. 1.11.4 stops a direct or TLS download past
the page budget unless it is on course to finish within twice the budget; the
same PDF now stops at 26 s as `failure_kind: timeout`, and ordinary reads are
unchanged.

## What changed because of this

| Finding | Change in 1.11.4 |
|---|---|
| Light idles at about a fifth of the API's memory | Guided Setup's first question is Light or Full |
| A slow download held a read for 311 s | Downloads are held to the page budget |
| Nobody could see what the API was doing | `/stats` reports requests per route, loaded models and the indexing queue |
| The layout worker's 10-minute spare went unused | Its warm window defaults to 3 minutes |
| The reranker holds about 290 MB, and a blind test found no quality gain ([rerank-shortlist](../../../rerank-shortlist/README.md)) | Off by default; `DETHROTTLED_RERANK=1` opts in |
| ONNX spinning, arena shrinkage, arena limit, `malloc_trim` | None adopted: no measured gain |

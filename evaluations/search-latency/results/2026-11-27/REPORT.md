# Search latency, 1.9.9 against 1.11.0: measured 27 Nov 2026

**Question.** Bert's 1.10.1 review measured search 10 to 15% slower than the
night before (fast 620 ms against 583, web 815 against 718) and asked for a cold
rerun before calling it a regression. Did 1.10 or 1.11 code make search slower?

**Protocol.** `evaluations/search-latency/measure.py`, run inside the live API
container so both versions use the same network, SearXNG and browser worker.
The 1.9.9 source (8a96d74) and the 1.11.0 source each ran in their own process
with an empty data directory (no shared search cache, waymarks off). Queries
alternated between them, 2 s apart, and none was asked twice: 16 `fast` and 16
`web` queries, 8 per version per profile. Times are wall-clock `POST /search` as
a caller sees it; `engine_ms` is the search's own `search_elapsed_ms` (the
discovery chain and its upstreams). Raw rows: `results.json`.

**Result.**

| Profile | Version | Median | Range | Median engine time | Median time after the engines |
|---|---|---|---|---|---|
| fast | 1.9.9 | 663 ms | 594–945 | 655 ms | 12 ms |
| fast | 1.11.0 | 682 ms | 583–947 | 662 ms | 13 ms |
| web | 1.9.9 | 982 ms | 756–2,979 | 903 ms | 89 ms |
| web | 1.11.0 | 1,526 ms | 784–2,570 | 1,419 ms | 78 ms |

For a random pair of queries, 1.11.0 was the slower one 55% of the time on both
profiles: no difference this sample can see. The `web` medians differ by half a
second, but `web` times are two clusters (about 0.8 s when the first doors
answer, 1.4 to 3 s when the chain waits for more), both versions land in both,
and the whole difference is engine time. The code that runs after the engines
(ranking, dates, row assembly, 1.11's `date_agreement` included) takes the same
12 to 13 ms on `fast` and is slightly faster on `web`. The 1.10 changes to the
search path are a status record per direct door and one retained-document
lookup per row (15 lookups: 0.2 ms).

**Conclusion.** No code regression found. Bert's 10 to 15% is within what the
upstream engines vary by between runs; this sample cannot rule out a small
difference, and eight queries per cell is too few to resolve one under the
`web` profile's spread.

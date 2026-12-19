# Does the reranker pick the better page?

Since 1.8.3 the local Ettin reranker reorders only results two and three; the
first-stage winner keeps its place (letting Ettin order the whole list put the
canonical source first on 8 of 50 queries, against 41 of 50 with the lead
protected). Ettin swapped two and three on 9 of 12 fresh live searches, so it
changes which page a two-result read gets. This asks whether that swap helps.

`compare.py` takes the provider's order from a throwaway API with the reranker
off, scores results two and three with the shipped `rerank.rerank_rows` inside
the same image (and stops if the model did not score), and, wherever Ettin's pick
differs, reads both pages and asks a blind judge (evaluation only, as in
`evaluations/search-policy`) which better answers the query, twice with the order
swapped. A verdict that changes with the order counts as a tie. `verify.py`
checks the hashes and recomputes every count.

```sh
python3 evaluations/rerank-shortlist/compare.py --out evaluations/rerank-shortlist/results/DATE
python3 evaluations/rerank-shortlist/verify.py evaluations/rerank-shortlist/results/DATE
```

## 19 December 2026, 1.11.3

60 fresh queries (technical and general), judge `deepseek-v4.1-flash:cloud`.

| | Queries |
|---|---|
| Ettin and the provider pick the same page | 32 |
| They differ, judged | 28 |
| Judge prefers Ettin's page | 13 |
| Judge prefers the provider's page | 11 |
| Tie (verdict changed with the order) | 4 |

Net preference for Ettin per judged query: +0.07, 95 % bootstrap interval
−0.29 to +0.43. That is no measurable advantage, while the loaded model costs
about 290 MB of memory and a burst of CPU on first use
([efficiency](../efficiency/results/2026-12-19/REPORT.md)). From 1.11.4 the reranker is off by
default and remains an opt-in (`DETHROTTLED_RERANK=1`). Judge verdicts are a
proxy, not ground truth; a larger or differently built query set could find a
small effect either way.

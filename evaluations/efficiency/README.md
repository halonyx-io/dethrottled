# API efficiency under a burst

How much CPU and memory does the API container use for one fixed burst of reads,
where does the work after the answer come from, and does memory come back? The
questions come from a load test of 1.11.3 on 2026-12-19, which saw bursts near 14
cores, CPU still busy after the responses, and memory that stayed high.

`measure.py` starts a throwaway API container beside a running stack (the same
image and environment, its browser, search and workers) with its own **empty**
data volume, so caches start cold and live data is never touched. Per run it
warms the models, waits until the container is quiet, then fires five concurrent
`/search-and-fetch` (limit 8, `fresh`) and one `/research`, and reads the
container's own cgroup every second: CPU time, memory and anonymous memory. It
records the tail (seconds from the last answer until CPU is quiet again) and
memory 120 and 300 seconds after the answer.

Variants alternate within one window, the second round in reverse order. Every
run uses new queries, so search and extraction caches are cold; a later window
uses other `--facets`. Each run therefore reads different live pages, which
makes latency vary from run to run far more than any setting here does.
`verify.py` checks the hashes and recomputes every summary from the raw samples.

`onnx_lab/sitecustomize.py` applies candidate ONNX Runtime and glibc options to
the unchanged image for measurement only; it is never shipped.

`stack_memory.py` measures a whole freshly started stack, Lite (Guided Setup's
override) or Full (the default), with empty volumes and no local `.env`, at idle,
after a few reads and five minutes later. It runs the checkout's own version
unless `--version` names another. It was called `light_stack.py` until 1.14.0,
when Light was renamed Lite.

`embedding_lab.py` compares multilingual embedding models on Belebele passages in
11 languages (same-language and cross-language retrieval, speed and peak memory),
each alone in the API image with no network.

```sh
python3 evaluations/efficiency/measure.py --out evaluations/efficiency/results/DATE --rounds 2
python3 evaluations/efficiency/verify.py evaluations/efficiency/results/DATE
python3 evaluations/efficiency/stack_memory.py --shape lite --out evaluations/efficiency/results/DATE-stack
python3 evaluations/efficiency/stack_memory.py --shape full --out evaluations/efficiency/results/DATE-stack
python3 evaluations/efficiency/embedding_lab.py fetch DATA_DIR
python3 evaluations/efficiency/embedding_lab.py run e5-int8-rr DATA_DIR
```

| Window | Results |
|---|---|
| 19 Dec 2026, 1.11.3: seven configurations, two rounds | [results/2026-12-19](results/2026-12-19/) |
| 19 Dec 2026, 1.11.3: glibc arena limit and `malloc_trim` | [results/2026-12-19-malloc](results/2026-12-19-malloc/) |
| 19 Dec 2026, 1.11.3: a fresh Light stack | [results/2026-12-19-light](results/2026-12-19-light/) |
| 21 Dec 2026, 1.14.0: fresh Full and Lite stacks, x86-64 (Full with int8 E5) | [results/2026-12-21-stack-x86_64](results/2026-12-21-stack-x86_64/) |
| 21 Dec 2026, 1.14.0: fresh Full and Lite stacks, ARM64 (Full with int8 E5) | [results/2026-12-21-stack-arm64](results/2026-12-21-stack-arm64/) |
| 21 Dec 2026: multilingual embedding models and int8 E5, x86-64 and ARM64 | [results/2026-12-21-embeddings](results/2026-12-21-embeddings/) ([report](results/2026-12-21-embeddings/REPORT.md)) |

See [the 1.11.3 report](results/2026-12-19/REPORT.md) for what the first windows showed and
what changed because of them, and [the embeddings report](results/2026-12-21-embeddings/REPORT.md)
for why 1.14.0 ships E5 as int8.

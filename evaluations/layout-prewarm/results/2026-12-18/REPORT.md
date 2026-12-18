# Pre-warmed layout children: measured 18 Dec 2026

**Question.** Every layout conversion runs in a fresh child process so that one
PDF cannot leak memory or state into the next. How much of a conversion is that
child starting up, and can the startup move off the request path without giving
up one child per document?

**Where the time goes.** Inside the 1.11.1 layout worker, for the 1-page ruled
table fixture: importing torch took 0.98 s, importing docling 1.67 s, building
the pipeline and loading its models 3.22 s, and the conversion itself 1.6 s
(1.55 to 1.61 s over three conversions in one process). A child's resident
memory was 943 MB after loading and peaked at 1301 MB converting. Each job in
1.11.1 pays all four steps; the parent between jobs holds about 32 MB.

**Change.** After each conversion the worker starts the next child, which loads
docling and the default converter (OCR on, English: what the API asks for unless
told otherwise), writes `READY` and waits for one job on stdin. The next PDF goes
to that child. It still converts exactly one document and exits, is still killed
with its process group on a deadline, disconnect or cancellation, and is started
only after the previous child is gone, so a conversion never shares CPU or
memory with the next child's loading. A spare nobody uses is stopped after
`WORKER_WARM_SECONDS` (600 by default; Compose maps
`DETHROTTLED_LAYOUT_WARM_SECONDS`).

**Protocol.** `measure.py dethrottled-docling:1.11.1
dethrottled-docling:prewarm-candidate dethrottled_layout-models results.json 4`
on the AMD64 test host (16 host threads; each worker held to 4 CPUs and 8 GiB as in Compose,
`OMP_NUM_THREADS=4`). Two throwaway workers, each on its own copy of the live
model volume, on a network of their own; the live stack was not touched. Four
rounds of three documents, jobs alternating between the two workers and the
order flipped each round, 10 s between jobs (inside the warm window). Then a
third worker with a 45 s window: one job, a second job, 60 s of nothing, a third
job. Fixtures are the repo's `ruled-table.pdf` and `scanned-table.pdf` and a
6-page PDF built from them (three of each). Raw results: `results.json`.

**Result.** Medians of four, seconds per conversion as the API would see it:

| Document | 1.11.1 | pre-warmed | saved |
|---|---|---|---|
| ruled table, 1 page | 8.62 | 2.54 (first job cold: 9.45) | 6.1 |
| scanned table, 1 page | 8.77 | 2.78 | 6.0 |
| mixed, 6 pages | 17.64 | 11.46 | 6.2 |

Every pair returned the same text length and table count. The saving is a
constant six seconds, so it matters most for short documents, which is most of
what the layout worker sees (the API sends it at most ten pages by default,
`DETHROTTLED_LAYOUT_PAGE_BUDGET`).

**Cold path.** The first job of the pre-warmed worker took 9.45 s and the job
after its spare expired 8.75 s, against 8.55 to 10.87 s for 1.11.1: the cold
path is unchanged.

**Memory.** cgroup figures 10 s after a job:

| | process (anon) | total charged |
|---|---|---|
| 1.11.1 between jobs | 32 MiB | 578 MiB |
| pre-warmed, spare waiting | 622 MiB | 1002 MiB |
| pre-warmed, spare expired | 32 MiB | 399 MiB |

The difference between the two columns is page cache, mostly the model files
each child reads; the kernel reclaims it under pressure. It explains a reading
of 662 MiB for an idle 1.11.1 layout worker on the same host that day, which had
looked like a leak: the process held 33 MiB.

**Trade.** About 590 MiB of process memory for up to ten minutes after the last
PDF, for six seconds off every PDF that arrives in that time. Peak memory is
unchanged (a job and a loading spare never overlap). A quiet worker is back to
32 MiB.

**Not measured.** Speech (media worker) and formats keep cold children; whether
the same change pays for them is a separate measurement. Non-default OCR
settings (another language, OCR off) still skip the imports in a pre-warmed
child but build their own converter, an estimated 3 s; not timed here.

# Installation choices and measured requirements

Use the **managed stack** for the complete default engine. A Python-only install
is useful as a library or lightweight HTTP server, but Python extras cannot
supply Docker workers, the browser, Tesseract or legacy system converters.

| Route | Prerequisites | Capabilities |
|---|---|---|
| `pip install dethrottled` then `dethrottled stack up` | Python 3.10+, running Linux Docker Engine and Compose plugin v2+; native AMD64 or ARM64 | Five default services from the release's prebuilt images (four with `--lite`, which leaves out Tor); sources bundled in the distribution build any image that cannot be downloaded, and on AMD64 always build the browser image |
| GitHub clone then `docker compose up -d` | Git, Linux Docker Engine and Compose | The same five default services from the prebuilt images (add `-f docker-compose.lite.yml` after `-f docker-compose.yml` for Lite); `--build` builds them from the checkout |
| Standalone `dethrottled` or direct library calls | Python 3.10+; optional libraries/system tools/workers as needed | Available features depend on what is installed and configured |

Docker Desktop must use Linux containers. Native Linux AMD64/ARM64 stacks were
measured; Windows/macOS **Python** CI is not a full Docker Desktop performance
evaluation. A GPU is optional. Default measurements use software rendering on
both devices. [GPU setup](READ-PLANNER.md) and dated GPU evidence remain separate.

Package installation starts no services and downloads no model weights. Explicit
startup downloads the release's prebuilt images (the API image includes the corpus
weights) and builds any it cannot download. First use of speech downloads its model into a separate volume.
Network access and free disk space are required for these steps. The CLI checks
Docker, Compose, platform and the requested port, reports host CPU/RAM, and never
installs system packages, elevates privileges or changes firewall settings.

## Full and Lite

`docker compose up` and `dethrottled stack up` start **Full**. `dethrottled stack up
--lite` starts **Lite**, and a later `stack up` keeps the shape; from a checkout,
`docker compose -f docker-compose.yml -f docker-compose.lite.yml up -d` does the
same. Guided Setup (`dethrottled stack configure`) offers both. Both expose the
same API routes and MCP tools.

| | Full | Lite |
|---|---|---|
| Containers | API, DNB browser, SearXNG, format worker, Tor | The same without Tor |
| Background corpus indexing; multilingual E5 | On; on (int8) | Off; off |
| Search over Tor | On (last fallback) | Off |
| Ettin reranker | Off unless enabled | Off |
| Images (1.14.0, uncompressed), AMD64 | API 1.42 GB, DNB 1.91 GB, format worker 0.63 GB, SearXNG 0.39 GB, Tor 0.05 GB: about 4.4 GB | The same less Tor |
| Images, ARM64 | API 1.43 GB, DNB 1.65 GB, format worker 0.66 GB, SearXNG 0.39 GB, Tor 0.06 GB: about 4.2 GB | The same less Tor |
| Optional speech (`media`) | Adds a 1.27 GB image (1.12 GB on ARM64) and a model downloaded on first use | Not offered |

Memory of whole fresh 1.14.0 stacks, idle, then after four concurrent searches
with reads and a PDF, and five minutes later, on an x86-64 mini PC (8 cores, 16
threads, 30 GiB) and an ARM64 board (8 cores, 11 GiB)
([x86-64](../evaluations/efficiency/results/2026-12-21-stack-x86_64/),
[ARM64](../evaluations/efficiency/results/2026-12-21-stack-arm64/)):

| | Idle | After reads | Five minutes later |
|---|---|---|---|
| Full, x86-64 | 1,416 MiB | 2,818 MiB | 3,078 MiB |
| Full, ARM64 | 1,038 MiB | 3,507 MiB | 2,274 MiB |
| Lite, x86-64 | 1,345 MiB | 2,050 MiB | 2,156 MiB |
| Lite, ARM64 | 995 MiB | 2,254 MiB | 1,391 MiB |

The browser is most of the idle figure and most of the swing after reads. Full's
API holds about 1 GiB after reads (the MiniLM and int8 E5 embedding models), Lite's
about 0.2 GiB. These are observations of that test, not minimum requirements:
more pages at once, large documents and long sessions use more. Guided Setup
recommends Lite when Docker has less than 8 GiB of memory and plans for 12 GiB of
free disk (15 with speech), which leaves room for builds, caches and retained
data.

On AMD64 the DNB browser image is built locally, because it contains Google
Chrome, which is not redistributed; every other image, and on ARM64 the DNB image
too (with Debian's Chromium), is downloaded prebuilt from GHCR.

## Historical 1.4.0 measurements

| Recorded default-stack workload | ARM64 edge device | x86_64 mini PC |
|---|---:|---:|
| CPU | 4 Cortex-A55 + 4 Cortex-A78 cores | Ryzen 7 5800U, 8 cores / 16 threads |
| RAM visible to the OS | 11.29 GiB | 30.76 GiB |
| Peak sampled container working set | 4.99 GiB | 6.63 GiB |
| Logical uncompressed Crawl4AI image alone | 10.08 GiB | 7.62 GiB |

These memory figures cover the default services during the recorded workload,
excluding other host processes. They are neither idle consumption nor a safe
total-RAM recommendation. Optional inference, concurrency and larger inputs add
cost. The renderer image is the largest individual default image; allow space
for the other images, builds and retained data as well.

The [1.4.0 two-device report](../evaluations/install-showcase/results/2026-11-04/REPORT.md)
records tested hardware, sampled working-set memory/CPU, image sizes, startup
and model initialization. Those are observed costs for a fixed workload,
**not universal minimum requirements**. Public source availability can change,
and ordinary services remained active on the hosts.

Docker image sizes are logical uncompressed sizes, not download sizes or additive
unique disk requirements. Shared layers, architecture, build cache, retained
source data, corpus growth and optional model caches change actual disk use.
A named volume surviving shutdown is expected; `stack down` does not reclaim it.

The default DNB worker runs one browser installation through Patchright for
search, rendering and browser interaction: Google Chrome on amd64, Debian's
Chromium on arm64. It runs two headed instances of it: the drive browser, and a
render browser with default graphics that starts on demand and closes when idle.
Rendered pages are extracted by the API; the worker carries no extraction
library. The 1.14.0 worker image is 1.91 GB logical on amd64 (Chrome) and
1.65 GB on arm64 (Chromium). Compose
limits it to 4 GB of memory,
4 CPUs and 2,048 tasks (threads count: a full benchmark load peaked at 1,124)
and grants `NET_ADMIN` for its egress firewall at start.

## Optional workers

<picture>
  <img src="assets/profiles.svg" alt="Worker/profile breakdown">
</picture>

| Profile | Adds | Resource policy |
|---|---|---|
| Default | API, DNB, SearXNG, format worker, Tor | DNB capped at 4 GiB and four CPUs; format worker 2 GiB; Tor 256 MiB and one CPU |
| `media` | CPU speech recognition | Faster-Whisper `small`, int8; 3 GiB container cap; persistent model cache |

Container caps are safety ceilings, not memory reservations or proven minima.
More concurrent pages, large workbooks, longer audio and corpus indexing can cost
more than these fixtures. Input/page/row limits and supervisor deadlines still
apply. Read [configuration](CONFIGURATION.md) before increasing them.

Selecting a different profile adds/updates its services; it does not remove
previously started optional services. To return to a precise smaller selection,
run `stack down`, then `stack up --profile default` (or `media`). Data
and model volumes remain available across that cycle.

[Benchmark results](BENCHMARKS.md) · [Python installation](PYTHON.md) · [Operations](OPERATIONS.md)

## Corpus v2 resource budgets

The [Corpus v2 evaluation](../evaluations/corpus-v2/results/2026-11-05/REPORT.md)
measures normalized storage and real-model process memory separately. The default
256 MiB combined vector-matrix budget excludes model weights, tokenizer/ONNX
workspaces, Python and SQLite overhead; it is not an overall RAM cap. The paired
real-model development captures were approximately 1 GiB peak RSS. Full-source
indexing can increase storage and work for a fixed document collection, even
though normalized storage is smaller at matched vector counts. See
[Corpus operation](CORPUS.md) for the soft disk target, bounded cleanup and knobs.


The local [retrieval reliability candidate](../evaluations/retrieval-reliability/REPORT.md)
measures the additional extraction-only time and peak RSS for selective coverage
comparison on both architectures. These figures exclude embedding-model memory
and do not establish new universal minimum requirements. Final publication and deployment verification is recorded with the 1.5.2 release.

## Filtering overhead

The [adblock evaluation](../evaluations/adblock/README.md) separates per-process
list memory, startup parsing CPU and complete browser workloads. These are measured
additional costs for the recorded snapshot, not new universal machine minimums.

## Comparing deployment memory

Record the exact service set when comparing memory. A full installation
(including the optional media worker and a separately deployed HTML-to-PDF
worker) is not the default stack. Report the memory metric, model
initialization, warmed browser/cache state and background load. Idle observations
after one workload are not universal RAM requirements or proof of a memory leak;
container limits are not reservations. Comparisons with other engines require
comparable service scope, workload and accounting. Long-document text extraction
and optional table/model inference have separate costs.

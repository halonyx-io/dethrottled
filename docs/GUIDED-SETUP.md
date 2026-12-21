# Guided Setup

Guided Setup is an interactive command in the Dethrottled Python CLI. It
checks the Docker host, recommends settings, saves a plan (a Compose override)
only after confirmation, and offers to start the stack with it.

```sh
dethrottled stack configure --project my-web-tools --output guided.json
dethrottled stack status --project my-web-tools
```

If you decline to start it there, apply the plan later with
`dethrottled stack up --config guided.json`. You only need Guided Setup to size
a stack to your machine: `dethrottled stack up --lite` or `--full` starts either
shape with the defaults.

The prompts explain each choice. Press Enter for the recommendation or select
another numbered option. At the end the plan is shown as one summary line (and
what it leaves out); it is saved only when you say yes, and an existing file is
replaced only after a second yes. The managed stack reuses its applied plan on
subsequent starts.

- **Lite or Full.** The first question, with what each contains and its
  measured memory ([Full and Lite](REQUIREMENTS.md#full-and-lite)). Lite runs
  search, page reads (the browser included), documents, research and batch
  jobs, and turns off the optional work: the Ettin reranker, background corpus
  indexing, multilingual E5 embeddings and search over Tor (whose container is
  then not started). It uses the default reader profile. Full asks about each
  of those instead, plus optional speech transcription. The API and MCP surface
  is identical in both: a Lite stack answers every route, and corpus search
  still reads whatever was indexed before. `stack up --lite` or `--full`
  switches later; nothing is migrated. Lite is recommended when Docker has less
  than 8 GiB of memory. (Until 1.14.0 Lite was called Light; a plan saved as
  `light` still loads.)
- **Clients and host use.** One local agent, several local clients, and remote
  clients have different concurrency needs. Separately say whether this host
  also runs important workloads. Remote clients use the [authenticated adapters](PUBLIC-ACCESS.md).
- **Capabilities.** Every profile includes web search, browser interaction, and
  standard document reading, PDF tables included. Add speech transcription when
  required. The wizard explains model downloads and estimated disk space.
- **Resource limits.** Recommendations consider Docker CPU and memory limits
  and current host headroom when observable. Choose one or two simultaneous
  browser renders and separate budgets for embeddings and optional workers,
  reranking, and API-side OCR. The reranker starts at half of Docker's logical
  CPUs, rounded down with a minimum of one. The OCR recommendation uses the
  same starting point with a maximum of eight threads per Tesseract process.
  Search depth and per-read
  timeouts stay unchanged. When Linux exposes mixed CPU capacities, the
  recommendation accounts for them. The scheduler remains free to place
  threads across cores.
- **Ranking and corpus.** In a full setup, choose whether to enable the local
  Ettin reranker, whether to index eligible reads automatically, whether to add
  multilingual E5 beside English MiniLM, and whether to keep the Tor search
  fallback. Pausing indexing preserves existing corpus data and its retention
  policy.
- **Graphics.** A render device can be present without being accessible.
  When one is accessible, the GPU is the recommendation: Chrome
  then reports the real GPU instead of a software renderer and used about a
  third of the CPU per page in testing. The plan passes the DRM render node and
  its card node with both groups. Hardware use is verified when the browser
  worker starts, with software rendering as the fallback.
- **Browser network.** `Native` (recommended): public pages connect directly,
  HTTP/3 included, and each browser runs as its own user confined by a kernel
  firewall the worker loads at start. That needs Docker to grant the worker
  `NET_ADMIN`; if it cannot, the worker refuses to start and `stack status`
  says why. `Gate`: every page through the worker's proxy.
- **Browser identity.** The machine's timezone and language are detected and
  passed to the browser, so it does not report UTC from another country.
  Nothing is invented: these are the machine's own settings.

`dethrottled stack up` without a saved plan applies the same truthful
detections by itself: timezone, language and an accessible GPU on a native
Linux engine (`DETHROTTLED_GPU=off` opts out of the GPU). Sizing choices stay
with the wizard.

On a local native Linux Docker Engine, the wizard checks the filesystem backing
Docker, OS-visible RAM, available RAM, loopback port and render-node access.
For Docker Desktop or a remote Docker context, host-side disk, port and GPU
checks may be unavailable. Estimates are planning guidance and first startup
still checks readiness.

## Apply to a checkout

The saved file is a regular Compose override. Use the project name, port and
profile printed by the wizard. For example, for a default-profile project:

```sh
DETHROTTLED_BIND=127.0.0.1 DETHROTTLED_PORT=8787 docker compose -p my-web-tools \
  -f docker-compose.yml -f guided.json up -d
```

Add `--profile media` before `up` if the plan selected speech transcription.
For Lite with the defaults and no plan, a checkout has its own overlay:
`docker compose -f docker-compose.yml -f docker-compose.lite.yml up -d`.
Use the same Compose project as the existing deployment to retain its volumes.
Applying a plan can recreate services. Switching to a smaller profile does not
stop workers already running under a previous profile. See [operations](OPERATIONS.md) for shutdown and
[requirements](REQUIREMENTS.md) for retained state and resource costs.

[Quick start](QUICKSTART.md) · [Configuration](CONFIGURATION.md)

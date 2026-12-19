# Configuration

[Guided Setup](GUIDED-SETUP.md) recommends Docker worker and inference settings
and saves them as a reviewable Compose override.

<picture>
  <img src="assets/profiles.svg" alt="Default stack and optional profiles">
</picture>

Base Compose runs the API, DNB browser, SearXNG and the MSG/XLSB format reader.
DNB handles browser discovery, JavaScript rendering and interaction. Optional profiles add local speech and PDF layout.
Authenticated remote adapters are a separate overlay. The API image already contains native readers, Tesseract and
corpus weights; a source install requires explicit dependencies and setup.

Ettin is off by default (since 1.11.4). In a blind test on 60 fresh queries it
picked the better of results two and three no more often than the search
provider's own order did, while costing about 290 MB of memory
([measured](../evaluations/rerank-shortlist/README.md)). Set `DETHROTTLED_RERANK=1`
before starting either stack to use it; the API then seeds its project cache on
first startup. Search retains its prior
ordering if the model is unavailable or cannot score the full batch. The
`ranking` trace records `neural_rerank_unavailable` or `neural_rerank_fallback`.
By default the first-stage winner keeps its slot and Ettin orders positions
two and three. `first_stage_lead_retained` records that policy. Raw
`neural_score` is available on scored rows, and provider positions remain
available for diagnostics.
The API uses the FP32 ONNX export with ONNX Runtime's CPU provider and applies
the published Ettin scoring head in FP32. REST and MCP forward the API's
scores and ordering. The Compose and managed-stack paths accept the same
token, character, depth and thread settings.

## PyPI-managed installation

After `pip install dethrottled`, use `dethrottled stack up` to start the complete
default stack without a Git clone. Docker Engine and Compose are prerequisites.
See [Python installation and worker management](PYTHON.md) for profiles, state
locations and lifecycle commands.

## GitHub base installation

```sh
docker compose up -d --build
```

No `.env` file is required. Copy `.env.example` only to override defaults.
`.env` is Compose interpolation, not an automatic container environment export.
Only names mapped by the selected Compose files reach their services. Other
application settings need an `environment` entry in a local override. Inspect
`docker compose config` locally; its output can contain secrets.

| Interpolated name | Default | Purpose |
|---|---|---|
| `DETHROTTLED_AUTO_WORKERS` | `1` in Compose | Discover started local speech/layout/format workers; explicit URLs or `off` take precedence |
| `DETHROTTLED_BIND`, `DETHROTTLED_PORT` | `127.0.0.1`, `8787` | Host API publication |
| `DETHROTTLED_CHAIN_PATIENCE` | `20` | Seconds a search waits on the web chain (DDG Lite, the index doors, the browser, the onion doors, Google) once another engine has rows. Past it the search returns what it has, and says so: the `web` entry in `attempts` has `status: capped` with `capped_after_seconds`, and `discovery.providers.web.status` is `capped`; the chain finishes in the background and caches what it finds. With nothing else answered, and always for profile `thorough`, the chain is waited for in full. `0` always waits |
| `DETHROTTLED_CHEAP_DISCOVERY` | `1` in Compose | Static DDG Lite probe before browser fallback; standalone default 0 |
| `DETHROTTLED_LAYOUT_WARM_SECONDS` | `180` | Layout worker: seconds a loaded docling child waits for the next PDF after a conversion (600 until 1.11.4; a home deployment held a spare for 10 minutes after each lone PDF and never used one in 12 hours, while PDFs read together arrive seconds apart). It holds about 620 MB of process memory while it waits and saves about 6 s of imports and model loading on each conversion it serves; the first PDF after a quiet spell starts cold. Each child still converts one document and exits. `0` starts every conversion cold ([measured](../evaluations/layout-prewarm/README.md)). `/v2/status` shows it working: `workers.layout.metrics.spare` is `standby` while a child waits (`none` otherwise), with `warm_starts`, `cold_starts`, `spares_expired` and `warm_seconds` beside it |
| `DETHROTTLED_INDEX_DOORS` | `yahoo,bing` | Result pages read directly, in order, when DDG Lite refuses or answers thinly; each is paced and rested on its own for half an hour after a refusal or decoy page. Empty turns them off |
| `DETHROTTLED_TOR` | `1` | Search over Tor: DuckDuckGo's onion service, then Brave's, asked only when every door from this server's address has refused. `0` switches it off in the API and stops the `tor` container from connecting to Tor at all. Also honoured by `dethrottled stack up` |
| `DETHROTTLED_TOR_SOCKS`, `DETHROTTLED_TOR_CONTROL` | `tor:9050`, `/run/tor-control/control` in Compose | Where the API reaches the `tor` service; unset outside Compose, which leaves the door `not_configured` |
| `DETHROTTLED_TOR_DEADLINE` | `45` | Seconds a Tor search may take in all, both providers and retries included (measured 25 Nov 2026: DuckDuckGo's onion 2.5 to 10 s, Brave's 22 to 35 s per answered query) |
| `DETHROTTLED_TOR_CONCURRENCY` | `2` | Distinct Tor searches in flight at once; identical ones share one request, and others report `busy` rather than queue past the deadline |
| `DETHROTTLED_TOR_COOLDOWN` | `600` | Seconds an onion provider rests after refusing on a fresh circuit too (longer if its `Retry-After` asks) |
| `DETHROTTLED_GOOGLE_LAST_RESORT` | `1` | Ask Google through the headed browser only when every other web route gave nothing. `0` turns it off |
| `DETHROTTLED_SUPPLEMENT_WAIT` | `1.0` | Seconds from the start of a search that supplements (Yahoo, Yandex, Mwmbl) are waited for; later ones are dropped for that search and reported `capped`. `thorough` waits for all; `fast` waits `DETHROTTLED_FAST_GRACE` after the web chain |
| `DETHROTTLED_WAYBACK_DATES` | `0` | `1` lets search rows that no engine, snippet or URL dates ask the Internet Archive when it first captured them (`date_hint.source: archive_first_seen`, a lead, never `published_at`). Off by default: measuring about 100 lookups four at a time got this server's address refused by web.archive.org (26 Nov 2026), and so did 20 lookups one at a time at 20 a minute (27 Nov, `evaluations/wayback-rate`) |
| `DETHROTTLED_WAYBACK_RATE`, `DETHROTTLED_WAYBACK_WAIT` | `20`, `0.5` | Archive lookups per minute across the whole process (the `wayback` client library uses 24 to match the Archive's hard limit), and seconds a search waits for them; later answers serve the next search. A refused connection stops lookups for an hour |
| `DETHROTTLED_MWMBL_WAIT` | `2.5` | Mwmbl's own wait, from the start of a search (measured 25 Nov 2026: median 1.9 s, within 1 s only 2 times in 10). A search where Mwmbl is slow comes back up to this late; lower it to favour speed |
| `DETHROTTLED_FAST_GRACE` | `0.3` | `fast`: seconds after the web chain answers that Yahoo's page (its dates) is still waited for |
| `DETHROTTLED_SUPPLEMENT_EVERY` | `3` | One novel supplement row after every N primary rows (0: all supplements after the primary rows) |
| `DETHROTTLED_STATIC_MIN_CHARS` | `80` | A short page with no sign of JavaScript-built content (no app markers, at most three external scripts, little inline script) is accepted from plain HTTP/TLS at this many characters instead of going to the browser |
| `DETHROTTLED_DIRECT_DOORS` | `1` | `0` turns off the direct Bing/Yahoo page reads entirely (doors and supplements) |
| `DETHROTTLED_MWMBL` | `1` | Mwmbl's keyless API as a supplement for web/balanced/thorough. `0` turns it off |
| `DETHROTTLED_RESEARCH_MAX_MS` | `20000` | The time budget of a research call that sets no `max_ms` (1.11; before, there was none). `0` turns the default off, so an unset `max_ms` means no overall limit again |
| `DETHROTTLED_RESEARCH_SPARE_READS` | `1` | Extra page reads research queues beyond `max_sources`, so a failing read is already covered; finished spares warm the cache |
| `DETHROTTLED_MULTILINGUAL_CORPUS` | `1` in Compose | Enable E5 alongside MiniLM; standalone opt-in |
| `DETHROTTLED_EXTRACT_CACHE_CHARS` | `4000000` | Retained extraction budget. It exceeds the 1,000,000-character response limit so a long source (a whole book, a large specification) stays retained: continue with `read_document` at `next_offset`. Text clipped at this budget is reported as partial (`partial_reason: extraction_cache_limit`). |
| `DETHROTTLED_RENDER_BUDGET` | `-1` | No hourly renderer quota; 0 disables; positive values cap/window |
| `DETHROTTLED_RENDER_CONCURRENCY` | `2` | Active render work at the API and DNB. Base Compose passes the same setting to both. |
| `DETHROTTLED_HEADED_SETTLE` | `1` | API: after a headed read's first capture, take a second, settled look (network quiet, scroll until stable) and keep it only when it reads more; `0` disables it |
| `DNB_NETWORK_SETTLE_SECONDS` | `3` | DNB render: wait at most this long for the page to settle (network idle, or stable visible text) before capture, within the render budget. `0` disables it. Set on the DNB service. |
| `DNB_SCROLL_MAX_ADDED_CHARS` | `50000` | DNB render and `settle`: stop scrolling once this much text has been added (endless feeds). A round that adds height but less than `DNB_SCROLL_MIN_TEXT_GROWTH` characters (lazy images) also ends scrolling. Pages whose single `<article>` holds most of the text are not scrolled. |
| `DNB_SCROLL_MIN_TEXT_GROWTH` | `100` | Characters of new visible text a scroll round must add for scrolling to continue. |
| `DNB_SETTLE_STABLE_SECONDS` | `0.6` | DNB render and `settle`: readiness ends at network idle, or once visible text of at least `DNB_SETTLE_MIN_TEXT` characters has not changed for this long, whichever comes first (still bounded by `DNB_NETWORK_SETTLE_SECONDS`). |
| `DNB_SETTLE_MIN_TEXT` | `500` | Visible characters below which a page is treated as still loading and keeps waiting for network idle. |
| `DNB_SCROLL_ROUNDS`, `DNB_SCROLL_PAUSE_SECONDS` | `10`, `0.6` | DNB render: scroll to the end until the document stops growing, within the render budget, so infinite-scroll pages load later items. A page that does not grow costs one pause; endless feeds return larger text. `0` rounds disables it. Set on the DNB service. |
| `DETHROTTLED_DRIVE_SESSION_TTL`, `DETHROTTLED_DRIVE_MAX_SESSIONS` | `1800`, `8` | Browser session expiry and capacity |
| `DETHROTTLED_READ_SESSION_IDLE_SECONDS` | `300` | Close an automatic read's browser page after this long unused (0 = use the session TTL), including a page handed over as `read_plan.browser_session`. Reads that finish without recovery close their page at once and keep cookies and storage in a checkpoint; under memory pressure the renderer closes idle read pages before refusing work. Named `/drive` sessions are unaffected |
| `DETHROTTLED_WAYMARKS` | `1` | Waymarks: skip a read step a site has failed the same way 3 reads running while a later step worked (`DETHROTTLED_WAYMARK_STREAK`), and fail at once on a site whose browser challenge went unresolved 3 reads running. Skipped steps are retried after `DETHROTTLED_WAYMARK_PROBE_HOURS` (6); known walls after `DETHROTTLED_WAYMARK_WALL_PROBE_MINUTES` (30). Public hosts only, stored as keyed hashes in `waymarks.json`; one caller's record applies to other callers only once a second caller has seen the same. `0` turns it off |
| `DETHROTTLED_ENGINE_POLICY` | `1` | News profile: news engines lead the menu in policy order (DuckDuckGo News, Google News, Qwant News, Reuters, Bing News), interleaved within the usual caps, and undated landing pages go last. An engine whose dated-result yield stays below a quarter of the best engine's over 10+ searches is moved to the back, never removed. Engine names and counts only, in `engine-policy.json`. `0` restores the old order |
| `DETHROTTLED_SEARXNG_ENGINES` | `duckduckgo news,qwant news` | News engines asked through SearXNG for the news profile; only these are queried. Bing News comes from its own RSS, which keeps dates |
| `DETHROTTLED_NEWS_SEARXNG_SECONDS` | `1.5` | Time cap for the news profile's SearXNG call (`timeout_limit`); engines answering later are dropped for that search and listed as `capped` (status `degraded`); one miss never rests an engine, but `DETHROTTLED_SEARXNG_CAP_STRIKES` (3) misses running rest it for the usual half hour, reported as `rested_after_caps` |
| `DETHROTTLED_NEWS_FRESH_DAYS`, `DETHROTTLED_NEWS_PER_SITE` | `7`, `2` | News order: results dated within this many days first, then undated, then older, then front pages, social posts and headline roundups; at most this many leading places per site (the rest follow, never removed). `engine_order.ordering` counts what each rule moved |
| `DETHROTTLED_NEWS_FEEDS`, `DETHROTTLED_GNEWS_DECODE` | `google-news,reuters`, `6` | Google News and Reuters (Google News limited to reuters.com) read from Google News RSS, with each link decoded to the publisher's URL through Google's own page; at most this many links decoded per engine. Empty turns both off and falls back to resolving Google News headlines through Bing |
| `DETHROTTLED_CACHE_HUB_SECONDS`, `DETHROTTLED_CACHE_LIVE_SECONDS`, `DETHROTTLED_CACHE_FEED_SECONDS`, `DETHROTTLED_CACHE_PRODUCT_SECONDS`, `DETHROTTLED_CACHE_LIMITED_SECONDS` | `900`, `300`, `600`, `21600`, `3600` | How long a read is served from cache when it is a front or section page, a live blog, a feed, a shop product page (a `Product` declaration or a shop URL such as `/ip/`, `/dp/`, `/products/`), or a limited read (thin, suspect or a gate page). Other reads keep 21 days. A copy cached under an older, longer rule expires by the current one |
| `DETHROTTLED_STALE_CACHE_SECONDS` | `259200` (3 days) | A cached read older than this, or from a build that did not record its version, is returned with `stale: true` and a `stale_cache` warning |
| `DETHROTTLED_404_SHELL_RULE` | `1` | A 404/410 from both the plain and the TLS read ends the read there unless the error page looks like a JavaScript app shell. `0` sends every 404 on to the renderer, as before 1.10 (measured in `evaluations/not-found-rule`) |
| `DETHROTTLED_404_TITLE_RULE` | `1` | A scripted 404/410 page whose title or first heading says it is a not-found page counts as static, so the read ends before the renderer (1.11; MDN, kubernetes.io and react.dev went to the browser for the same 404). `0` restores the 1.10 test |
| `DETHROTTLED_ALLOW_LINK_LOCAL` | `0` | `1` lets reads reach link-local addresses (169.254.0.0/16, fe80::/10) and cloud metadata services, which every read otherwise refuses, redirect hops included (1.11). Only for a trusted server with a real need; the browser worker's firewall still refuses them |
| `DETHROTTLED_SKILL_PATH` | unset | Where `GET /skill` reads the skill from; by default the copy shipped with the build (`/app` in the image, the checkout, or the wheel's bundled stack) |
| `DETHROTTLED_TLS_HEDGE_SECONDS` | `3` | If plain HTTP has had no response at all for this long, start TLS impersonation alongside it and use the first usable answer. A response that has begun (a download in progress) is never raced. `0` turns it off |
| `DETHROTTLED_RENDER_TABS_PER_CONTEXT` | `3` | DNB: concurrent renders of one site for one caller share a browser context as tabs (up to this many) instead of being refused |
| `DETHROTTLED_RENDER_BUSY_RETRY_MAX`, `DETHROTTLED_RENDER_BUSY_REST` | `2`, `15` | When the renderer refuses a read for capacity (memory, queue, slots) and asks to retry within this many seconds, retry once; if still refused, pause rendering this many seconds without the escalating cooldown. Unnamed 429/503 and connection failures keep `DETHROTTLED_TIER_COOLDOWN` |
| `DETHROTTLED_BROWSER_GRAPHICS` | `auto` in Compose | Drive browser: verify exposed hardware through GL EGL, fall back to software; `mesa` retains GL, `default` retains original args. The render browser always uses default graphics (half the CPU per page) |
| `DETHROTTLED_BROWSER_CHANNEL` | `auto` | DNB: `auto` uses Google Chrome when the image has it (amd64) and Patchright's Chromium otherwise (arm64). The image holds one browser, chosen at build time with `--build-arg DNB_BROWSER=chromium`; `chromium` here is for such an image. Always headed |
| `DETHROTTLED_BROWSER_NETWORK` | `native` in Compose | DNB: `native` lets public pages connect directly (HTTP/3 included). Their Chrome runs as its own UID, which an nftables egress firewall (loaded and verified at start; needs `cap_add: NET_ADMIN`) confines to public addresses and the worker's DNS filter; the filter applies the HaGeZi list and never returns a private address. Private-network reads and host allowlists run in a second Chrome whose UID can reach only the CONNECT gate. If the firewall cannot be loaded or verified, the worker refuses to start. `gate` is the 1.8 arrangement, chosen explicitly: every context through the gate, no firewall. `/health` reports `network_lane` |
| `DETHROTTLED_BROWSER_TIMEZONE`, `DETHROTTLED_BROWSER_LANG` | empty (UTC); `scripts/compose-auto.sh` and Guided Setup fill them from the host | DNB: the browser's timezone (IANA name, e.g. `Asia/Kuala_Lumpur`) and language (e.g. `en_GB.UTF-8`), so it reports the machine's own settings instead of UTC. The language is also set as each browser context's locale, so the `Accept-Language` header and `navigator.language(s)` agree (`en-GB`) |
| `DETHROTTLED_BROWSER_DISABLE_FEATURES` | `JXLImageFormat` | DNB: Chrome features turned off, comma separated, merged into Patchright's own `--disable-features` list (Chrome keeps only one such switch). JPEG XL is off because DataDome on forbes.com refuses Chrome 157 advertising it with an en-US language. Empty turns nothing off |
| `DETHROTTLED_EGRESS_DENY` | empty | DNB native lane: extra CIDRs the public browser may never reach (comma separated), on top of private, reserved, link-local, multicast, CGNAT, documentation and translation ranges and every network the container has a route to. Add the host's public addresses or internal ranges that are routed via the default route |
| `DETHROTTLED_GATE_PORTS` | `20000-20999` | DNB native lane: the loopback ports CONNECT gates listen on; the only destination the scoped browser's UID may reach |
| `DETHROTTLED_READ_PLAN_SECONDS` | `30` | Additional recovery admission budget, clamped to 0–120; in-flight operations retain their transport timeout |
| `DETHROTTLED_USER_AGENT` | `dethrottled/<version> (automated fetcher)` | The identity dethrottled sends wherever it names itself: page reads, the official site APIs (Stack Exchange, GitHub, PubMed, npm, Crossref, OpenAlex) and the local SearXNG call. Empty or unset uses the default, which names no project, organisation or contact (1.11.1); put your own contact here if you want sites to be able to reach you. Browser-like and real-browser reads use a browser's identity instead |

The base file maps internal worker URLs and optional worker/key variables.
The complete interpolation map is in `docker-compose.yml` and the agents overlay;
this table covers the main controls. Keep mutable data in named volumes. Do not
point the model directory at an empty mounted path that hides the baked weights.

Component settings are not Compose interpolation; set them on the named service
through a local override:

| Name | Default | Applies to |
|---|---|---|
| `DETHROTTLED_CACHE_MAX_BYTES` | `536870912` | API: cache footprint ceiling; oldest rows are evicted past 90% and compacted |
| `DETHROTTLED_CACHE_MAINTENANCE_EVERY` | `200` | API: writes between expiry/size maintenance runs; `0` disables automatic runs |
| `DETHROTTLED_BROWSER_IDLE_SECONDS` | `900` | browser worker: close the separate render browser after this many idle seconds; `0` keeps it warm. A cold start adds about 2 s to the next rendered read; keeping it open costs about 300-500 MB |
| `DETHROTTLED_MEMORY_PRESSURE` | `1` | browser worker: ask Chrome to release caches after crawl/drive; `0` disables |
| `MCP_TOOL_PROFILE` | `full` | MCP adapter: `core` exposes six high-use tools; `full` exposes all 21 (`dethrottled mcp --tools`) |
| `MCP_BACKEND_TOKEN` | unset | Set by `dethrottled mcp` from `DETHROTTLED_TOKEN`: the bearer it sends to a REST gateway |
| `DETHROTTLED_SEARCH_FANOUT` | `0` | API: one extra intent-aware query variant; extra upstream requests |
| `DETHROTTLED_RERANK` | `0` (Compose `1` until 1.11.4) | API: use the local Ettin 68M fp32 ONNX reranker when `DETHROTTLED_RERANK_MODEL` is set |
| `DETHROTTLED_RERANK_MODEL` | empty | Directory produced by `scripts/fetch-rerank-model.sh`: Ettin 68M fp32 `model.onnx`, `tokenizer.json`, `config.json` and the `2_Dense`/`3_LayerNorm`/`4_Dense` modules |
| `DETHROTTLED_RERANK_MAX_TOKENS` | `512` | Tokenizer truncation length, clamped to the model maximum |
| `DETHROTTLED_RERANK_TEXT_CHARS` | `3000` | Characters of labelled title, URL and snippet or passage before token truncation |
| `DETHROTTLED_RERANK_DEPTH` | `3` | Shortlist depth including any protected first slot. Candidates beyond it retain first-stage order. |
| `DETHROTTLED_RERANK_KEEP_FIRST` | `1` | Protect the first-stage winner. Set to `0` to let Ettin order the entire shortlist. |
| `DETHROTTLED_RERANK_THREADS` | `8` | ONNX CPU threads for reranking; the tested configuration |
| `DETHROTTLED_SEMANTIC_CACHE` | off | API: `1` or a SQLite path enables the separate paraphrase cache |
| `DETHROTTLED_SEMANTIC_CACHE_THRESHOLD` | `0.55` | MiniLM cosine threshold; tune only with a labelled paraphrase set |
| `DETHROTTLED_SEMANTIC_CACHE_TTL` | `21600` | Seconds before a semantic cache entry is ignored |
| `DETHROTTLED_SEARCH_PROFILE` | off | Browser worker: `1` or a path persists search cookies/localStorage |
| `DETHROTTLED_SEARCH_PROXIES` | empty | Comma-separated provider proxies; round-robin per search call |
| `DETHROTTLED_<PROVIDER>_API_KEYS` | empty | Comma-separated keys for `exa`, `tavily` or `parallel`; legacy single key still works |

## Automatically connected local workers

The format reader starts by default. Speech and layout inference stay optional
because their model downloads and memory requirements differ from ordinary web
reading. Enable either, or both with the `full` profile:

```sh
docker compose --profile full up -d --build
```

Use `--profile media` or `--profile layout` for just one. The API discovers those
fixed service names through Docker DNS; no extra URLs or core restart are needed.
Discovery misses are cached for ten seconds. Capabilities and `/v2/status` reflect
what is present. `DETHROTTLED_AUTO_WORKERS=0` disables discovery. An explicit worker
URL takes precedence; `off` disables one reader even when its service is running.
Source installs do not discover network services unless explicitly enabled.

| Worker | Defaults and prerequisites |
|---|---|
| Media | Faster-Whisper `small`, CPU int8, 3 GiB container cap, one active conversion, 50 MiB input, 30 minutes audio, 570-second supervisor deadline; cached weights in media-models |
| Layout | Docling 2.145.0/CPU PyTorch, 8 GiB/four CPUs, one active conversion, 50 MiB, up to 100 selected pages, 180-second deadline; layout-models volume; a pre-loaded child waits 3 minutes after each conversion (`DETHROTTLED_LAYOUT_WARM_SECONDS`) |
| Formats | Tika 3.3.3 for MSG/XLSB only, 2 GiB/two CPUs, 1 GiB Java heap, 50 MiB, one conversion, 60-second deadline |

Media/layout can need an initial model download. Their `/ready` and `/metrics`
are private; `/v2/status.workers` probes them with a ten-second cache. An unready
worker with `initialization=first_use_download` is waiting for its first model
download; the requested conversion initiates it without a key. Cancellation
or deadline kills and reaps supervised conversion children before releasing
admission. Each conversion runs in a fresh child that exits afterwards. Media loads its model in that child, which adds latency to every job; layout starts the next child, loaded, as soon as a conversion ends, so a PDF that arrives within the warm window skips about 6 s of loading. Optional workers have
resource caps; the base API/browser services have no explicit Compose CPU quota
or overall memory cap. `shm_size` is not a total RAM limit.

`WHISPER_MODEL` and `MEDIA_MAX_SECONDS` are mapped by the media overlay. Larger
speech models need separate memory/quality measurements. The [1.4.0 evaluation](../evaluations/install-showcase/results/2026-11-04/REPORT.md)
exercised both inference workers on AMD64 and ARM64 with fixed fixtures. That
does not certify arbitrary documents, longer audio or every graphics profile.

## Corpus models

MiniLM and E5 are corpus retrievers, not live-web neural rerankers. E5 uses a
separate model-versioned index and reciprocal-rank fusion. MiniLM's floor is
0.22; E5's is 0.77. These are calibrated retrieval cutoffs, not truth scores.
`DETHROTTLED_EMBED_THREADS` defaults to 4. A supervised backfill resumes committed
progress on schema 1; check `/v2/status.multilingual_backfill`. [Corpus v2](CORPUS.md) uses its durable queue instead and exposes it
under `/corpus/stats.index`. Disabling E5 preserves MiniLM. Schema 2 supports
conservative `support=standard` retrieval and warned `support=broad` candidates;
the latter retains useful single-model multilingual matches at a precision cost.

For source installs, use `pip install '.[all]'` and
`./scripts/fetch-models.sh --multilingual`, then set the printed model/revision
variables. Optional extras do not start Docker workers. See [Python](PYTHON.md).

## Application workload controls

These process settings need explicit Compose mappings/overrides when not already
mapped. Change them against recorded coverage and failure cases, not just latency.

| Variable | Default | Meaning |
|---|---|---|
| `DETHROTTLED_BROWSER_RECOVERY` | `auto` | Browser worker: observed host-scoped navigation recipes and bounded readiness; `off` disables them. Forwarded by base Compose. |
| `DETHROTTLED_THIN_CHARS` | `600` | HTML threshold; structured short documents differ |
| `DETHROTTLED_SHELL_MAX_TEXT`, `DETHROTTLED_SHELL_HTML_RATIO` | `2048`, `20` | A direct/TLS HTML read with less text than this and at least this many HTML bytes per text character is an application shell: it is kept only as a fallback and rendering tiers are tried |
| `DETHROTTLED_PAGE_BUDGET`, `DETHROTTLED_PAGE_BUDGET_BULK` | `60`, `25` seconds | Ladder budgets for one read and for each read of a search-and-fetch or research. Checked before each step, and during a direct or TLS download: past the budget a download continues only while it is on course to finish within twice the budget (judged from its length and rate), otherwise it stops with `failure_kind: timeout` (`download_timeout` in the attempt). A known recovery case can receive a bounded headed attempt afterward |
| `DETHROTTLED_CONNECT_TIMEOUT` | `2` seconds | Direct/TLS connection establishment per attempt/address; does not shorten direct response reads. Resolver time and multiple addresses can exceed this; workers retain their own deadlines. |
| `DETHROTTLED_TLS_TIMEOUT` | `8` seconds | TLS streaming low-speed allowance; its connect allowance is bounded by `DETHROTTLED_CONNECT_TIMEOUT`. |
| `DETHROTTLED_RENDER_TIMEOUT`, `DETHROTTLED_RENDER_PAGE_MS` | `25` seconds, `20000` ms | Renderer transport/browser timing |
| `DETHROTTLED_RENDER_MAX_WAITING`, `DETHROTTLED_RENDER_PER_CLIENT` | `32`, `8` | Renderer waiting bounds |
| `DETHROTTLED_RENDER_QUEUE_SECONDS` | `60` | Renderer admission wait |
| `DETHROTTLED_HEADED_QUEUE_SECONDS` | `60` | Headed admission wait; one active, 32 total/eight per caller waiting |
| `DETHROTTLED_CHALLENGE_WAIT_SECONDS` | `15` | Headed polling deadline, separate from queue and request timeouts |
| `DETHROTTLED_MAX_HTML_BYTES`, `DETHROTTLED_PDF_MAX_BYTES`, `DETHROTTLED_DOC_MAX_BYTES` | 10,000,000; 25 MiB; 50 MiB | Input limits |
| `DETHROTTLED_OCR_PAGE_CAP`, `DETHROTTLED_OCR_PAGE_TIMEOUT` | `8`, `30` seconds | OCR work bounds |
| `DETHROTTLED_OCR_THREADS` | Embedding-thread setting, then visible CPUs | API-side Tesseract threads per process. Guided Setup writes this independently in its Compose override. |
| `DETHROTTLED_DOC_MAX_ROWS`, `DETHROTTLED_DOC_MAX_CELL` | `2000`, `32767` | Table window/cell defaults; request overrides remain bounded |
| `DETHROTTLED_CORPUS_MAX_PASSAGES`, `DETHROTTLED_CORPUS_RETENTION_DAYS` | `50000`, `90` | Corpus retention; cache lifetimes unchanged |

Mesa exposes its actual llvmpipe software renderer. It needs no GPU passthrough,
fingerprint injection or unsafe SwiftShader opt-in. Graphics-heavy sites can use
more CPU; select `default` if the compatibility override causes trouble.

## Remote access and external options

Use [public adapters](PUBLIC-ACCESS.md) for remote authentication, namespace and
admission setup. Base Compose does not install a reverse proxy or public TLS.
The [HTML-to-PDF overlay](PDF_WORKER.md) is separate and currently publishes host
port 8788 on all interfaces.

Optional `DETHROTTLED_EXA_API_KEY`, `DETHROTTLED_TAVILY_API_KEY` and
`DETHROTTLED_PARALLEL_API_KEY` stay server-side and require explicit `engines`
selection. Default profiles never spend them. No model API is required for the
standard workflow. The fetch ladder ignores robots.txt but retains local
pacing, deadlines and storage limits.

[Documentation home](README.md) · [Agent guide](AGENT-UPGRADES.md) · [API](API.md) · [Evidence](EVIDENCE.md)

[Corpus v2](CORPUS.md) documents separate harvest, lexical,
semantic, database and matrix budgets, public eligibility, migration and rollback.

## Every other setting

Settings that need no change in an ordinary deployment. Each is listed so that
nothing the code reads is undocumented; `scripts/release_audit.py` fails a
change that adds a setting without a row here.

### Service wiring (set by Compose)

| Name | Default | Meaning |
|---|---|---|
| `DETHROTTLED_HOST` | `127.0.0.1` | Address `dethrottled serve` binds (`--host` overrides); read [network and diagnostics](OPERATIONS.md#network-and-diagnostics) before changing it |
| `DETHROTTLED_SEARXNG_URL` | empty; `http://searxng:8080` in Compose | The bundled SearXNG, used for the Yandex supplement. Empty: no SearXNG supplement |
| `DETHROTTLED_RENDER_URL`, `DETHROTTLED_BROWSER_SEARCH_URL` | empty; `http://dnb:19888` in Compose | The browser worker, for rendered reads and for browser search and `/drive`. Empty: those tiers are off |
| `DETHROTTLED_DNB` | `0`; `1` in Compose | API: sign each browser request with the caller's scope for the DNB browser worker |
| `DETHROTTLED_LAYOUT_WORKER_URL`, `DETHROTTLED_MEDIA_WORKER_URL`, `DETHROTTLED_FORMAT_WORKER_URL` | empty | An explicit worker address. Empty: `DETHROTTLED_AUTO_WORKERS` finds `docling-worker:19891`, `media-worker:19889` and `format-worker:19892` when they run |
| `DETHROTTLED_DATA_DIR` | the platform data directory; `/data` in the image | Caches, corpus, jobs and learned records |
| `DETHROTTLED_CACHE` | `<data dir>/cache.sqlite` | The search and extraction cache database |
| `DETHROTTLED_ADBLOCK` | `1` | `0`: no ad/tracker filtering and no list updates ([filtering](ADBLOCK.md)) |
| `DETHROTTLED_DNB_PRIVATE_KEY`, `DETHROTTLED_DNB_PUBLIC_KEY` | `<data dir>/dnb/issuer.pem`, `issuer.pub`; the public key at `/trust/issuer.pub` for the browser worker | The API's key for signing browser requests, and the public half the browser worker checks them with. Keep the private key with the data volume |
| `DETHROTTLED_MODEL_DIR` | the platform cache directory; `/opt/dethrottled/models` in the image | Local models (embeddings, reranker) |
| `DETHROTTLED_ENGINE_HEALTH` | `<data dir>/engine-health.json` | Where search-engine rest and health records are kept |
| `DETHROTTLED_ADBLOCK_DIR` | `<data dir>`; `/filters` in Compose | The shared filter-list directory |
| `DETHROTTLED_ADBLOCK_COMPONENT` | `api`; `browser` and `searxng` on those services | Which component a filter-state report describes |
| `DETHROTTLED_ADBLOCK_READER` | unset; `1` on the browser worker and SearXNG | `1`: use the filter list the API downloads, never download it |
| `DETHROTTLED_BROWSER_STATE_DIR`, `DETHROTTLED_DNB_STATE_DIR` | `/tmp/...`; `/state` in Compose | Browser worker: checkpoints, sessions and its signing state |
| `DETHROTTLED_CRAWL_SEPARATE` | `0` | Browser worker: `1` starts a separate Chrome for site crawls |
| `DETHROTTLED_BROWSER_SERVER_PUBLIC`, `DETHROTTLED_BROWSER_SERVER_SCOPED`, `DETHROTTLED_DNS_UPSTREAM_FILE`, `DETHROTTLED_EGRESS_FIREWALL` | set by the browser worker's start script | The two Chrome servers (public and scoped UIDs), the real resolver behind the DNS filter, and `verified` once the egress firewall is loaded. Never set them by hand: the native lane requires the verified firewall |
| `DETHROTTLED_WORKER_UID`, `DETHROTTLED_WORKER_GROUPS`, `DETHROTTLED_DNS_FILTER_UID`, `DETHROTTLED_PUBLIC_BROWSER_UID`, `DETHROTTLED_SCOPED_BROWSER_UID`, `DETHROTTLED_BROWSER_SHARED_GID` | `10002`, `10001`, `10003`, `10005`, `10006`, `10010` | Browser worker: the users its parts run as (the worker, the DNS filter, the public and scoped Chrome) and the group they share downloads through. The egress firewall rules are keyed to these users |
| `DETHROTTLED_XVFB_STARTED` | unset | Browser worker: set by its start script once the virtual display runs; never set by hand |

### Deployment

| Name | Default | Meaning |
|---|---|---|
| `DETHROTTLED_VERSION` | the package version | Image tag for every dethrottled image in Compose; raise it when you deploy a new build |
| `DETHROTTLED_GPU_RENDER_GID`, `DETHROTTLED_GPU_VIDEO_GID` | required by `docker-compose.gpu.yml` | Host groups of the GPU render and card nodes; `scripts/compose-auto.sh` sets them |
| `DETHROTTLED_GPU` | `auto` | Guided Setup: `off` never plans the GPU overlay |
| `DETHROTTLED_WORKER_THREADS` | `4` | Layout and speech workers: math library threads |
| `DETHROTTLED_STACK_HOME` | the platform data directory | `dethrottled stack`: where installed stacks live ([Python](PYTHON.md)) |
| `DETHROTTLED_QUIET` | unset | `1` silences the reranker's start-up messages |

### Remote access and the DPR client

| Name | Default | Meaning |
|---|---|---|
| `DETHROTTLED_TOKEN_REGISTRY`, `DETHROTTLED_CALLER_REGISTRY` | `/etc/dethrottled-access/tokens.json`; `/run/secrets/tokens.json` in the adapters overlay | The adapters' token registry, and the copy the API reads to check signed caller claims ([public access](PUBLIC-ACCESS.md)) |
| `DETHROTTLED_TOKEN_REGISTRY_FILE`, `DETHROTTLED_REGISTRY_GID` | `./secrets/tokens.json`, `10001` | Adapters overlay: the host registry file and its group |
| `DETHROTTLED_ADAPTER_CIDRS` | `127.0.0.1/32,::1/128`; plus `172.16.0.0/12` in the adapters overlay | Networks whose signed caller claims the API accepts |
| `DETHROTTLED_ADMISSION_DB` | `/var/lib/dethrottled-access/admission.sqlite` | Adapters: the shared admission state |
| `DETHROTTLED_CLIENT_CONCURRENCY`, `DETHROTTLED_GLOBAL_CONCURRENCY`, `DETHROTTLED_REQUESTS_PER_MINUTE` | `3`, `8`, `120` | Adapters: calls at once per client and in total, and calls a minute per client |
| `DETHROTTLED_MCP_PORT`, `DETHROTTLED_REST_PORT` | `18184`, `18186` | Adapters overlay: loopback host ports |
| `DETHROTTLED_URL`, `DETHROTTLED_TOKEN` | `http://127.0.0.1:8787`, unset | DPR command line and `dethrottled mcp`: the server and an optional bearer token (sent only over HTTPS or to this machine) |

### Reading

| Name | Default | Meaning |
|---|---|---|
| `DETHROTTLED_ENABLE_TLS` | `1` | `0` skips the browser-compatible TLS tier |
| `DETHROTTLED_TLS_IMPERSONATE` | `chrome` | The browser whose TLS handshake that tier presents |
| `DETHROTTLED_SHELL_RENDER_TEXT` | `1200` | A rendered page with less text than this is still a shell and goes on to the headed browser |
| `DETHROTTLED_RESTABLE_TIERS` | `render` | Shared tiers that may be rested when the service behind them is busy or down (never for one site's refusal) |
| `DETHROTTLED_TIER_BUDGET_WINDOW`, `DETHROTTLED_TIER_COOLDOWN_MAX` | `3600`, `3600` seconds | The rolling window for tier budgets, and the longest a tier is rested |
| `DETHROTTLED_OCR_DPI`, `DETHROTTLED_OCR_LANGS` | `150`, `eng+fra+ara+msa+chi_sim+chi_tra` | OCR resolution, and the Tesseract languages used when installed |
| `DETHROTTLED_LAYOUT_PAGE_BUDGET` | `10` | Pages a layout read may send the layout worker beyond the requested window |
| `DETHROTTLED_ENABLE_TRANSCRIPTS`, `DETHROTTLED_TRANSCRIPT_LANGS` | `1`, `en,en-GB,en-US` | Published captions for video pages, and the languages preferred |
| `DETHROTTLED_DOMAIN_HEALTH` | `1` | Learn which domains yield text; `0` turns it off |
| `DETHROTTLED_DOMAIN_MIN_ATTEMPTS`, `DETHROTTLED_DOMAIN_FLOOR`, `DETHROTTLED_DOMAIN_HALF_LIFE`, `DETHROTTLED_DOMAIN_SAVE_SECONDS` | `5`, `0.2`, `14` days, `60` seconds | Domain health: attempts before it counts, the success rate below which a domain's results are fetched last, how fast old evidence fades, and how often it is saved |
| `DETHROTTLED_WAYMARK_FRESH_HOURS`, `DETHROTTLED_WAYMARK_MAX_ENTRIES` | `24`, `20000` | How long a learned site skip is trusted, and how many are kept |
| `DETHROTTLED_PROBE_DIRECT`, `DETHROTTLED_PROBE_TLS`, `DETHROTTLED_PROBE_RENDER` | Wikipedia, Indeed, quotes.toscrape.com/js | Pages the explicit tier health check reads |

### Search and research

| Name | Default | Meaning |
|---|---|---|
| `DETHROTTLED_ENGINE_REST_SECONDS` | `1800` | How long an engine that refused is rested |
| `DETHROTTLED_SEARCH_PROXY` | empty | Older single-proxy form of `DETHROTTLED_SEARCH_PROXIES` |
| `DETHROTTLED_GNEWS_RESOLVE`, `DETHROTTLED_GNEWS_LOOKUPS` | `3`, `4` | News profile: Google News headlines resolved to their publisher, and lookups tried |
| `DETHROTTLED_SWEEP_DOMAINS`, `DETHROTTLED_SWEEP_THRESHOLD` | `4`, `0.35` | With `prefer_domains`: preferred domains searched directly when less than this share of results comes from them |
| `DETHROTTLED_PROBE_QUERY` | `technology` | The query the explicit search health check runs |
| `DETHROTTLED_RESEARCH_DEFER_HOSTS` | empty | Comma-separated hosts `/research` reads only after the others |

### Corpus

| Name | Default | Meaning |
|---|---|---|
| `DETHROTTLED_CORPUS_SCHEMA` | `2` | `1` returns to the version 1 corpus (rollback only) |
| `DETHROTTLED_CORPUS_AUTOINDEX` | `1` | `0` stops admitting reads to the corpus |
| `DETHROTTLED_CORPUS_DB_MIB`, `DETHROTTLED_CORPUS_VECTOR_MIB`, `DETHROTTLED_CORPUS_HARVEST_CHARS`, `DETHROTTLED_CORPUS_LEXICAL_CHARS`, `DETHROTTLED_CORPUS_PAGE_PASSAGES`, `DETHROTTLED_CORPUS_LONG_PASSAGES`, `DETHROTTLED_CORPUS_QUEUE` | `512`, `256`, `8000000`, `2000000`, `32`, `96`, `256` | Corpus v2 budgets ([corpus](CORPUS.md)) |
| `DETHROTTLED_MINILM_REVISION`, `DETHROTTLED_E5_REVISION` | pinned model commits | Embedding model revisions; vectors from another revision are not reused |
| `DETHROTTLED_CORPUS_FLOOR`, `DETHROTTLED_E5_FLOOR`, `DETHROTTLED_CORPUS_CHUNK`, `DETHROTTLED_CORPUS_OVERLAP`, `DETHROTTLED_CORPUS_INDEX_CHARS`, `DETHROTTLED_CORPUS_PRUNE_SECONDS` | `0.22`, `0.77`, `1200`, `200`, `4000`, `3600` | Version 1 corpus only: score floors, passage size and overlap, characters indexed per page, and how often expired rows are pruned |

## Ad/tracker filtering

`DETHROTTLED_ADBLOCK=1` is the default; `0` disables filtering
and updates across managed workers. See [coverage, diagnostics and limitations](ADBLOCK.md).

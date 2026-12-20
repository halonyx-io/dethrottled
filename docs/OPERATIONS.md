# Operations

Use the package-managed stack or run all enabled services from one checkout.
Preserve mutable state during updates. Runtime version, image source and agent contract are separate checks;
healthy processes alone do not establish useful web access.

## Package-managed installations

Run these commands in the Python environment used for installation:

```sh
python -m pip install --upgrade dethrottled
dethrottled stack up
dethrottled stack status
```

Repeat the original `--project`, `--port` and `--profile` options when using a
custom installation. `stack up` downloads the installed release's prebuilt
images, builds any it cannot download from the package's matching context, and
recreates the managed services; `stack up --build` builds every image instead.
Upgrading the package alone does not change running services. `stack down` preserves volumes. Use
[the Python guide](PYTHON.md) for profiles, isolation and state locations.

## Build and verify

For a Git checkout, get the images without starting anything (`create`
downloads the release's images and builds any it cannot download; add
`--build` to build them all from the checkout), check the API image offline,
and start:

```sh
docker compose create
api=$(docker compose config --images | grep dethrottled-api)
docker run --rm --network none --entrypoint python "$api" /app/verify_image.py
docker compose up -d
docker compose ps
curl -fsS http://127.0.0.1:8787/health
curl -fsS http://127.0.0.1:8787/v2/status
curl -fsS http://127.0.0.1:8787/v2/capabilities
```

The Docker image installs the tested Linux/Python 3.12 package versions from
`requirements/docker-py312.txt`; source installs retain their compatibility ranges.
Dependency/model layers precede application source so code-only rebuilds reuse them.
Changing the pins requires the release gates on both native architectures. All five Python Dockerfiles (API, browser, format, media and adapters) also pin
the same multi-architecture base-image digest, and the Tor image pins its Alpine
base by digest. This freezes the base image and declared Python package versions, not
every later apt download, browser asset or build byte. Refresh base digests
and dependency locks deliberately, then rerun native release gates.

The offline verifier checks those versions, dependencies and a real corpus embedding without
host model mounts. `/health` is liveness; `/ready` reports recent real-search observations (cold/stale
is unknown, not down, and polling sends no upstream search probes);
`/v2/status` probes configured workers and backfill. Test actual fresh search,
a known-source fetch and the specific optional worker formats you use. A 200
response can still contain failed reads or no useful search results.

For optional automatic Linux Mesa GPU setup, use `scripts/compose-auto.sh` in place
of `docker compose` for builds and updates. It selects the GPU override only when
host devices exist and supplies numeric groups. Verify `workers.browser.graphics`
in `/v2/status`; mapped devices alone do not establish hardware rendering. See
the [read planner and GPU setup](READ-PLANNER.md).

The speech profile lives in the base file and connects automatically. Use
`docker compose --profile media up -d`, as described in
[configuration](CONFIGURATION.md). Public adapters
are a separate profile or host-managed deployment.

## Publishing a release

The canonical repository is `halonyx-io/dethrottled`. Prepare a pull request with
the version set by `python scripts/bump_version.py <version>` (the package,
`pyproject.toml`, the README's checkout line and PyPI badge, and every Compose image default; tests
fail when one disagrees) and the release's entry in `src/dethrottled/changelog.py`,
then `python scripts/docs_reference.py` to regenerate the changelog page. Update
current guides while leaving dated test records intact. Build the candidate
API and adapter images (`docker compose -f docker-compose.yml -f
docker-compose.agents.yml build dethrottled mcp` with `DETHROTTLED_VERSION` set
to the new version) and run `python scripts/release_audit.py --candidate
<version>` beside the running stack. It first runs, offline, the same image
self-checks CI runs (the API image's `verify_image.py`, including `pip check`,
its packaged-documentation checks, and `pip check` in the adapters image), then starts the candidate API, MCP and
REST next to the stack's workers, checks the version and workers, records the real
response shapes (API, MCP, REST, and rare states such as a capped chain through
the real routes with only the network stubbed) into
`tests/fixtures/wire-shapes.json`, removes what it started, and fails on any
version, setting or documented field that does not match. Commit the recorded
shapes with the release. Every finding is fixed before the release, never
listed. Require all CI checks, including native AMD64/ARM64 fresh-stack
contracts, before merging and tagging `v<version>` at the tested commit.

Publishing a GitHub release triggers `.github/workflows/release.yml`. It checks
the tag against package metadata, builds a wheel and source archive, checks the
rendered metadata, and installs/imports the wheel in a clean environment before
uploading to PyPI. The workflow uses Trusted Publishing, not a stored API token.
Configure the existing PyPI project's GitHub publisher with owner `halonyx-io`,
repository `dethrottled`, workflow `release.yml` and environment `pypi`. A publisher
for an old repository does not authorize this repository. Remove obsolete
publishers after verifying the new one. TestPyPI requires its own publisher.

After PyPI, the same workflow publishes the six images (`api`, `dnb`, `tor`,
`formats`, `media`, `adapters`) as `ghcr.io/halonyx-io/dethrottled-<image>:<version>`.
Each is built natively on an AMD64 and an ARM64 runner, pushed by digest, and
joined under the version tag with a signed build-provenance attestation. The
browser image (`dnb`) is published for ARM64 only: on AMD64 it contains Google
Chrome, which is not ours to redistribute (THIRD-PARTY-NOTICES.md), so AMD64
hosts build it themselves. Only the
exact version is tagged (no `latest`), and the job fails rather than replace a
version that is already published. CI builds all six on both architectures for
every pull request, so a release cannot be the first build. New packages on
GHCR start private: after the first release that publishes an image, set each
package's visibility to public in the organization's package settings, once.
Verify each image after the release:

```sh
version=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
for image in api dnb tor formats media adapters; do
  docker buildx imagetools inspect "ghcr.io/halonyx-io/dethrottled-$image:$version"
  gh attestation verify "oci://ghcr.io/halonyx-io/dethrottled-$image:$version" --owner halonyx-io
done
```

Each image must list `linux/amd64` and `linux/arm64` (`dnb`: `linux/arm64`
only), and each attestation must verify. Then
start a fresh managed stack from the published wheel in an empty directory and
confirm that `stack up` downloads every image and builds none (on AMD64,
all but `dnb`).

Verify the release workflow and PyPI version/download hashes after upload; a
GitHub release alone does not prove PyPI publication. Attach the tested wheel,
source archive and SHA256 manifest to the GitHub release. Updating source, a
GitHub release or PyPI never upgrades an already running Docker deployment.

When upgrading from before 1.6.0, rebuild/recreate API and browser images plus SearXNG/Crawl4AI so
all four receive the filtering setting, shared cache volume and integration hooks.
Refresh host-managed MCP adapter code, workflow and version modules together;
its SDK remains pinned to 1.30.0. Verify actual worker filter observations and
public adapter/backend identity after rollout. See [filter operations](ADBLOCK.md).

For 1.6.1, rebuild the API and browser images, then recreate SearXNG/Crawl4AI
so their mounted filter modules reload too. Update the public adapter's shared
access module, MCP source, workflow and version module together; the SDK stays
pinned to 1.30.0. Preserve all data/browser/filter/model volumes. Existing cached
partial PDF extractions are not rewritten: use refresh/bypass to reassess them.
Reconnect MCP clients that cache instructions or tool schemas.

For 1.6.2, rebuild/recreate the API and browser services and refresh the host-managed
MCP source, workflow and application-version modules together. The MCP SDK stays
pinned to 1.30.0; unchanged supplementary/format/model workers need no restart.
MCP fetch/research/document reads now default to concise presentation; request
`response_format="detailed"` explicitly for full PDF text-layer blocks. REST keeps
its detailed default. Retained full text and source completeness are unchanged.
No cache/model/data volume reset is required. Refresh MCP tool descriptions.

For 1.7.0, rebuild/recreate the API and browser services and update the MCP source,
workflow and application version together. This loads host constraints, CSS field
extraction, site mapping and terminal-target handling on every affected transport.
The packaged root SKILL-dethrottled.md and generated references describe the new controls.
Unchanged workers and the pinned MCP SDK need no upgrade. Preserve all volumes.

For 1.7.1, rebuild/recreate the API and refresh the host-managed MCP application
version module so backend identity remains matched. Containerized adapters need
the matching adapter image. The browser runtime and unchanged parsing workers
need no restart. Preserve all volumes; no cache or corpus migration is required.
The default direct/TLS connect allowance is two seconds, independently of
response reading; override `DETHROTTLED_CONNECT_TIMEOUT` for slower networks.
REST still defaults to detailed responses and now warns on large text payloads.
The renamed root `SKILL-dethrottled.md` is included in the package and image.

For 1.8.1, use the base Compose configuration to build the API and DNB. Keep the
same Compose project name when upgrading an existing DNB deployment so that
`dnb-state`, `dethrottled-data` and model volumes remain attached. If the old
deployment supplied host-managed signing keys, preserve the issuer by installing
its private key as `dnb/issuer.pem` in the API data volume before the first start.
The API publishes the matching public key in `dnb-trust`. Keep the previous
deployment configuration and image IDs until the new stack passes smoke checks.

The speech and format workers use Compose networking. Operators using a host wake
proxy can retain their host-specific worker URL overrides.

For 1.8.2, rebuild the API and DNB with the existing Compose project and enabled
profiles. Rebuild the authenticated adapters together if you use them, and check
that they report a matching backend version. Keep the existing signing keys,
browser state, corpus and model volumes. Compose seeds the Ettin model at startup
and enables it by default. Set `DETHROTTLED_RERANK=0` to opt out. The default
SearXNG engine selection is unchanged.

For 1.8.3, rebuild the API, DNB and authenticated adapters with the existing
Compose project and enabled profiles, and update any operator override that pins
an adapter image tag. Keep all volumes; DPR creates `dpr-jobs.sqlite` in the API
data volume on first use. Ettin now orders only results two and three by default
and the first-stage winner keeps its slot (`DETHROTTLED_RERANK_DEPTH=3`,
`DETHROTTLED_RERANK_KEEP_FIRST=1`). DDG Lite titles and snippets, link text and
asset labels keep the spaces around inline markup; earlier releases joined
highlighted terms to their neighbours. Search and semantic caches written by
earlier releases can still hold joined snippets until they expire, so use
`cache_mode="refresh"` where that matters.

For 1.8.4, rebuild the API, DNB, browser and authenticated adapter images with
the existing Compose project and enabled profiles, and update any operator
override that pins an adapter image tag. Keep all volumes. Browser reads of
public targets now load subresources from any public host, rendered reads can
take a second settled capture, and DNB crawls scroll bounded infinite feeds.
The retained extraction budget defaults to 4,000,000 characters while responses
stay capped; an operator `.env` that pins `DETHROTTLED_EXTRACT_CACHE_CHARS` keeps
the old limit until it is raised. Cached extractions are not rewritten, so use
`cache_mode="refresh"` to reassess a page read by an earlier release.

For 1.8.5, rebuild the API, DNB and authenticated adapter images with the
existing Compose project and enabled profiles, and update any operator override
that pins an adapter image tag. Keep all volumes; no corpus migration is needed.
Search rows gain `duplicates`, `date_coverage` and `deduplication`, and fetched
pages report publisher-declared dates with `date_source: "page"`. Browser
settling now ends once visible text is stable, endless feeds stop at 50,000
added characters (`DNB_SCROLL_MAX_ADDED_CHARS`), and a target site's 403 or
timeout no longer rests the renderer for other sites.

For 1.8.6, rebuild the API, DNB and authenticated adapter images with the
existing Compose project and enabled profiles, and update any operator override
that pins an adapter image tag. Keep all volumes. The rewritten agent skill and
[third-party notices](../THIRD-PARTY-NOTICES.md) ship in the package and image.
Compose no longer pins an old version in the default user agent: leave
`DETHROTTLED_USER_AGENT` unset or empty to send the current version (since
1.11.1, without a project URL).

For 1.8.7, rebuild the API, DNB, layout (Docling) and authenticated adapter
images with the existing Compose project and enabled profiles, update any
override that pins an adapter image tag, and pull the new SearXNG pin
(2026.11.6). Keep all volumes. The API data volume gains `waymarks.json`,
`waymarks.key` (owner-only) and `engine-policy.json`; deleting them only resets
what was learned. Cached reads keep their old 21-day lifetime until they expire
or are refreshed; new front pages, feeds, live blogs and limited reads use the
shorter lifetimes. `/stats` no longer shows domain names to adapter callers.
The layout worker moves to torch 2.14.1 for a published torch advisory.

For 1.8.8, rebuild the API image (and the adapters with it, to keep versions
matched) with the existing Compose project; keep all volumes. News searches add
Google News and Reuters through Google News RSS and stop asking SearXNG for its
whole news category, which in 1.8.7 added undated Brave rows. Set
`DETHROTTLED_NEWS_FEEDS=` to turn the two new engines off.

For 1.8.9, rebuild the API and adapter images with the existing Compose project;
keep all volumes. News results are ordered fresh, undated, stale, then front
pages, social posts and headline roundups, with at most two leading places per
site; SearXNG's news call is capped at 1.5 s (a missed cap is reported as
`capped` and never rests the engine) and no longer asks its own Bing News engine.

For 1.8.10, rebuild the API and adapter images; keep all volumes. A SearXNG
engine that SearXNG itself briefly suspends after a missed time cap
(`Suspended: timeout`) is no longer rested for 30 minutes, and news searches
return `engine_order` (order, demotions and `ordering` counts) in the
`/v2/search` response. An engine rested by 1.8.9 recovers on its own within 30
minutes; removing its `searxng:` entry from `engine-health.json` clears it at once.

For 1.8.11, rebuild the API and adapter images; keep all volumes. A SearXNG
engine that misses the news time cap three searches running is rested for half
an hour (`rested_after_caps`) instead of being asked, and waited for, on every
search; a single miss still never rests it. The package description on PyPI now
uses absolute links, and `scripts/check_docs.py` rejects relative README links.
Reads of 50 heavily used sites start at their measured step and use official
keyless APIs where they exist (`sites.py`); Google's "unusual traffic" page and
similar block pages, including script-only verification pages such as
Google Scholar's, are reported as blocks instead of content (`/drive` reports
Google's `/sorry/` page as `access.status: challenge`); automatic
browser reads of a bare domain may follow its redirect to the `www.` host.

For 1.12.1, update every image to the new version tag (`docker compose up -d`,
or `docker compose build` with local names); keep all volumes. Only
`dethrottled stack up` and the README changed.

For 1.12.0, update the API, DNB, format, media and adapter images (Tor's
contents are unchanged). With the default image names `docker compose up -d`
downloads them from GHCR, except DNB on AMD64, which it builds (the image holds
Google Chrome, so it is not published for AMD64); a deployment that builds its own under local names
(`DETHROTTLED_IMAGE_REGISTRY=` in `.env`) rebuilds them with `docker compose
build`. A managed stack (`dethrottled stack up`) downloads them and removes the
images it built before 1.12.0. The docling layout worker is
gone: stop and remove its container (`docker compose --profile layout down`
before updating the checkout, whose new Compose file no longer knows that
profile, or `docker rm -f <project>-docling-worker-1` after), drop
`layout` from `COMPOSE_PROFILES`, remove `DETHROTTLED_LAYOUT_WORKER_URL`,
`DETHROTTLED_LAYOUT_PAGE_BUDGET` and `DETHROTTLED_LAYOUT_WARM_SECONDS` from
`.env`, and delete the `layout-models` volume once you no longer want it
(`docker volume rm <project>_layout-models`); keep the other volumes. PDFs
cached by the old reader are read again on their next request. MCP clients see
ten tools instead of 21: `document`, `fetch_job` and `server_info` replace fourteen
of the old ones, and `fetch` takes `links: true`. A client or agent prompt that
calls an old name breaks until it is updated; set `MCP_TOOL_PROFILE=legacy` on the
adapters service (or `dethrottled mcp --tools legacy`) to keep the 1.11 names
until 1.13. Refresh copies of the skill (`GET /skill`). REST routes are
unchanged, but `workflow.next_actions` entries now carry the 1.12 tool name and a
separate `action`; a REST client that posts `arguments` to `endpoint` is
unaffected.

For 1.11.4, rebuild the API and adapter images; keep all volumes. The local Ettin
reranker is now off by default: a deployment that sets `DETHROTTLED_RERANK=1`
keeps it, and one that relied on the Compose default loses it (about 290 MB less
memory; set `DETHROTTLED_RERANK=1` to keep it). The layout worker's warm window
defaults to 180 s (`DETHROTTLED_LAYOUT_WARM_SECONDS=600` for the old one). A slow
download now stops at about the page budget with `failure_kind: timeout`. The
adapters image copies `src/dethrottled/mcp_adapter.py` (it was
`adapters/mcp_server.py`); a host-managed adapter must install that file as
`server.py`. `/stats` adds `usage`, `models` and `corpus_indexing`.

For 1.11.3, rebuild the API image; keep all volumes. `/v2/status` now shows
the layout worker's warm window and the browser worker's service name and
network lane. No `DETHROTTLED_CRAWL4AI_*` name is read any more (the fetcher
stopped in 1.9.0; `/v2/status`, the health probe, the request filter and the
Compose budget default stopped now): use the `DETHROTTLED_RENDER_*` names and
`DETHROTTLED_PROBE_RENDER`. Before publishing a release, run
`python scripts/release_audit.py --candidate <version>` (see Publishing a
release); after deploying, `python scripts/release_audit.py --api <url>`
checks the running service.

For 1.11.2, rebuild the API and layout (`docling-worker`) images; keep all
volumes. Render tuning (`wait_for`, a non-default `render_delay`) now renders the
page under `render: "auto"`, so tuned reads can be slower and use the renderer
where they did not before. A search returns after `DETHROTTLED_CHAIN_PATIENCE`
(20 s) when another engine answered and the web chain had not. The layout worker
keeps a loaded child for `DETHROTTLED_LAYOUT_WARM_SECONDS` (600 s) after a
conversion, about 620 MB while it waits; `0` restores cold children.

For 1.11.1, rebuild the API and adapter images; keep all volumes. The default
user agent no longer names the project's GitHub organisation, and the official
site-API readers now send `DETHROTTLED_USER_AGENT` like page reads do (they had
a fixed identity naming the organisation). The REST gateway's `/health` reports
`service: dethrottled-rest-gateway`.

For 1.11.0, rebuild the API, adapter and browser-worker (`dnb`) images; keep all
volumes. Two defaults change what callers see. A research call with no `max_ms`
now stops after 20 s (`DETHROTTLED_RESEARCH_MAX_MS`; `0` restores no limit), and
a read of a link-local or cloud-metadata address is refused on every route,
loopback included (`DETHROTTLED_ALLOW_LINK_LOCAL=1` lifts it). Failed reads gain
`failure_kind: unreachable`: scripts that treated `unreadable` as "host down"
should look for it. `dnb` must be rebuilt for renders of a dead host to report
the host's own failure. `GET /v2/changelog` lists every change by release, and
`dethrottled routes check` lets a client fail at start-up when a route it uses
changed. Run `scripts/live_smoke.py` on a throwaway stack before deploying.

For 1.10.1, rebuild the API, adapter and browser-worker (`dnb`) images; keep all
volumes. It fixes what the first live run of 1.10.0 found: a 404 page behind a
Cloudflare check read as content (the worker now reports the status of the
document it read, so `dnb` must be rebuilt), the same page labelled `blocked`, a
`focus` miss swapping the plain read for a browser copy (which broke
`if_changed_from`), and a Stack Exchange question the API calls deleted still
waiting up to 15 s for the browser. `scripts/live_smoke.py` runs those cases and
the 1.10 features against a stack: run it on a throwaway stack before deploying.

For 1.10.0, rebuild the API and adapter images; keep all volumes. `/extract` and
`/search-and-extract` are gone (410 with the route to use): move any script still
calling them to `/fetch` and `/search-and-fetch`. A 404 whose page is a plain "not
found" now ends after the plain and TLS reads (measured 26 Nov 2026 on 13 URLs:
same outcome on every one, median 2.4 s to 1.2 s; `DETHROTTLED_404_SHELL_RULE=0`
restores the old ladder), and a headed 404 is a failed read: Stack Overflow's
"Page not found" had been returned as content. Shop product pages cache for six
hours instead of 21 days, older copies included, and cached rows say `stale`
when old. Research takes `max_ms`; `fetch` takes `if_changed_from`; `focus`
returns its passages in document order; `degraded_by` names failing engines;
`/v2/status` lists the direct doors; `GET /skill` serves the build's skill; a
page the caller already read dates its search rows; failed rows from internal
errors carry the full failure fields. Archive first-capture dates exist but are
off (`DETHROTTLED_WAYBACK_DATES`): measuring them got web.archive.org to refuse
this address. A CI test now fails when a field docs/API.md marks is missing from
the wire (it fails on 1.9.8).

For 1.9.9, rebuild the API and adapter images; keep all volumes. Both adapters
now set `X-Dethrottled-Version` (and `X-Dethrottled-Adapter-Version`) on their own
responses, so MCP clients see the build too (1.9.7 fixed only REST forwarding).
An engine resting after an earlier refusal no longer makes a search `degraded` or
`partial_results`; with Yahoo resting most of the day, nearly every search said
`degraded` although it worked. `date_engines` is on every profile
(`not_requested` where the profile does not use Yahoo or Bing). Failed reads
explain themselves like successful ones: `failure_kind`, a first `warnings` entry,
`acquisition`, `browser_recovery`, `render_browser` (a failed render's browser
report was discarded before) and `content_assessment.assessment_scope:
no_content`. The ladder is unchanged: 401/403 and challenges still escalate to the
headed browser, and a 404/410 from the renderer's real browser still ends the
read (checked 26 Nov 2026 on a Walmart listing that had been removed: the headed
browser got 404 too).

For 1.9.8, rebuild the API image and build the new `tor` image
(`docker compose build tor`); keep all volumes. Compose adds the `tor` service and
two volumes (`tor-state`, `tor-control`). Search gains its last doors, DuckDuckGo's and
Brave's onion services over Tor, asked only when every door from this server's
address has refused; it is on by default and `DETHROTTLED_TOR=0` switches it off (see Tor
search door below). Nothing waits for Tor: the stack starts and searches as before
while Tor connects or if it never does. Yandex is now asked with a 2 s cap, so a
slow answer counts as `capped` instead of a refusal; before, each SearXNG timeout
rested Yandex for 30 minutes although it usually answers in under a second.
Mwmbl is waited for up to 2.5 s (`DETHROTTLED_MWMBL_WAIT`) instead of 1 s: it
answered within 1 s on 2 of 10 live searches, so it was dropped from most.

For 1.9.7, rebuild the API and DNB images; keep all volumes. `produced_by_version`
now reaches fetch rows (1.9.6 stored it but the response omitted it); cached
assessments from before `assessment_scope` are labelled from their `pollution`
value; and the render browser launched at start-up records its start time, so
`render_browser` reuse is reported from the first render on. The REST gateway
forwards `X-Dethrottled-Version` (it dropped the API's header). Dates no longer
hang on Yahoo alone: while Yahoo rests after refusing this server, Bing's dated
snippets are asked for instead (also within the same search when Yahoo refuses),
with decoy pages rejected and rested, and `date_engines` reports which date source
answered. A full date in a result's own URL is now a dated lead for any engine's
rows (`date_source: url`), with no extra request.

For 1.9.6, rebuild the API and DNB images; keep all volumes. A cache hit no longer
erases an engine's last real observation (in 1.9.5 one cached search after a quiet
minute left `/ready` at `degraded` while every engine was answering); an engine's
last observation now stands however old, with its age. `/v2/status` component
statuses use one vocabulary (`ok`, `degraded`, `down`, `unobserved`,
`not_configured`). Responses carry `X-Dethrottled-Version`; `/v2/search` and
`/research` carry `version`; cached reads carry `produced_by_version`. Content
assessments say what they covered (`assessment_scope`). Rendered reads report
whether the render browser was reused. `/v2/search` accepts `diagnostics` as a
no-op. A short static page keeps its `<title>`.

For 1.9.5, rebuild the API, DNB and adapter images; keep all volumes. The REST
gateway also accepts `url` for one page (1.9.4 added it to the API and MCP only).
Yahoo's own date element is read as the provider date (`published_at`, `date_source:
structured`) instead of being left in the snippet; DDG's copies of the same URLs
take it through the usual merge. DDG Lite itself still shows no dates. The render
browser now stays open 15 minutes after its last use instead of 5 (a cold start
added about 2 s to a rendered read; it costs about 300-500 MB while open), so
rebuild the DNB image too. `crawl_site` also accepts `url`. `/ready` and
`/v2/status` report `initializing` (not `degraded`) until the first search after
start-up. `/extract` and `/search-and-extract` are marked deprecated aliases of
`/fetch` and `/search-and-fetch`; they still work. `fast` now waits up to 0.3 s
after DDG for Yahoo's page: with no grace its dates came and went between queries,
since Yahoo lands 50-440 ms after DDG on most of them.

For 1.9.4, rebuild the API and adapter images; keep all volumes. `fetch` (MCP and
HTTP) accepts `url` for one page as well as `urls`. `engines` names each engine once
(a Yahoo answer standing in for DDG and Yahoo's parallel page were listed as two).
Yahoo is asked before Bing when DDG refuses: its page is usually already in flight
beside DDG, while Bing often answers with decoys.

For 1.9.3, rebuild the API image; keep all volumes. A supplement that misses the
search's 1 s budget (`capped`) no longer marks the search `degraded`; it says
nothing about the engine's health.

For 1.9.2, rebuild the API image; keep all volumes. Yahoo's result page now runs
beside DuckDuckGo on `web`/`balanced`/`thorough`: DDG Lite snippets carry no dates
(0 of 80 rows) and 39 of 80 DDG rows gain one from Yahoo's copy (18 Nov 2026).
Supplements are waited for at most 1 s (Mwmbl 2.5 s since 1.9.8) and one follows every three primary rows (they
used to start at row eleven, invisible at limits up to ten). A Bing or Yahoo answer
standing in for DDG is no longer capped at three rows. `fast` is one round with no
neural rerank. A short page with no sign of JavaScript-built content is accepted from
plain HTTP instead of going to the browser. Measured and left as they are: Ettin
reranking only positions 2-3 (the full pool put the canonical source first on 8/50
benchmark queries against 41/50), query fan-out off (larger pools gave no clear top-5
gain, 3 Nov), and fetch latency (1.9.0 p50 3.6 s against 1.8.11's 3.7 s).

For 1.9.1, rebuild the API and DNB images; keep all volumes. Search: after DDG
Lite, Bing's and Yahoo's result pages are read directly (SearXNG's Yahoo engine
returned nothing on every live search, 17 Nov 2026) and Google in the browser is
the last resort. Google's `/goto` links are resolved one at a time and resolution
stops at Google's first throttle page (never waited out); the rest are matched to
rows already collected where the domain and title agree (`destination.inferred`)
or listed under `unresolved`. Measured 18 Nov 2026 on 8 queries: 35 of 65 Google
results resolved before the throttle; of the 30 throttled, 1 was recovered from
Yandex/Mwmbl alone (5 with every engine's rows). Mwmbl's keyless API replaces
SearXNG Yahoo as a supplement.
`engines` lists every provider that found a URL. Research resolves its candidates'
DNS concurrently (3-10 s saved per call) and keeps one spare read queued. `/status`
no longer turns degraded when the server has merely been idle for a minute. A site
with an official API reader is no longer skipped by its browser-wall record.

For 1.9.0, rebuild the API, DNB, format and adapter images; keep all volumes.
Measured in web-bench `browser-settings-ab` (rounds 1-6, 17 Nov 2026):

- **Chrome.** The browser worker runs Google Chrome on amd64 (Patchright's
  Chromium on arm64), always headed. `DETHROTTLED_BROWSER_HEADLESS`,
  `DETHROTTLED_CRAWL_HEADLESS` and `DETHROTTLED_CRAWL_GRAPHICS` are gone. The
  render browser keeps default graphics, which uses half the CPU of the Mesa
  drive browser.
- **No Crawl4AI.** The worker returns the rendered HTML, and the API extracts
  it whole-page (`extract.rendered_text`). On rendered pages this matched
  Crawl4AI's markdown fact for fact, with a third of the text. The render step
  is called `render` (it was `crawl4ai`) in `tier`, `acquisition_attempts`,
  `/stats` and site pins. Settings are `DETHROTTLED_RENDER_URL`,
  `_TIMEOUT`, `_PAGE_MS` and `_BUDGET`; the 1.8 `DETHROTTLED_CRAWL4AI_*`
  names are not read (rename them), and saved waymarks are translated on load. The
  `legacy-browser-search` and `legacy-crawl4ai` profiles and
  `docker/crawl4ai/` are removed; the old `browser-state` volume is unused and
  can be deleted by hand.
- **Native lane.** Public pages connect directly (HTTP/3 included), and Indeed
  reads again. The worker needs `cap_add: [NET_ADMIN]` (in the Compose file)
  and starts as root only to:
  - load an nftables egress firewall atomically and verify it from each identity;
  - start the DNS filter on 127.0.0.1:53;
  - start one unprivileged Playwright server per browser identity.

  Every long-running process then has empty capability and bounding sets and
  `no_new_privs`. The identities:
  - **public Chrome** (UID 10005), for search, render and /drive of public
    pages, may reach public addresses and the DNS filter only. It cannot reach
    loopback, private, reserved, link-local, multicast, CGNAT or translation
    ranges, cloud metadata, Docker peers, the host via the bridge, or any
    network the container has a route to (`DETHROTTLED_EGRESS_DENY` adds more);
  - **scoped Chrome** (UID 10006), for private-network reads and host
    allowlists, may reach only the CONNECT gate's loopback ports
    (`DETHROTTLED_GATE_PORTS`).

  The rules match the socket's owner, so they hold for HTTP, QUIC, WebSockets
  and WebRTC alike, whether adblocking is on or off. The DNS filter applies the
  HaGeZi list and never returns a private address. Chrome policy turns secure
  DNS off and stops WebRTC UDP outside a proxy, which also closes a STUN path to
  private addresses that the 1.8 gate did not cover. A gate with nothing
  chained behind it now refuses non-public destinations, which closes 1.8's
  path from browser-search pages to private addresses. If the firewall cannot
  be loaded or verified, the worker exits instead of starting.
  `DETHROTTLED_BROWSER_NETWORK=gate` is the 1.8 arrangement, chosen
  explicitly. Validation with destination-side listeners and packet captures
  is in web-bench `browser-settings-ab/security-1.9.0`.
- **GPU.** With `docker-compose.gpu.yml` (added automatically by
  `scripts/compose-auto.sh` when the host has `/dev/dri`), each browser identity
  gets the device groups. Chrome then reports the real GPU instead of llvmpipe,
  and uses about a third of the CPU per page (0.58 s against 1.96 s). It changed
  no site's blocking decision in a 56-load test (browser-settings-ab, round 9).
  `DETHROTTLED_BROWSER_TIMEZONE` and `DETHROTTLED_BROWSER_LANG` give the browser
  the machine's own timezone and language; compose-auto fills them from the host.
- **Browser identity, measured per site** (browser-settings-ab rounds 10-11):
  - Chrome 157's `Accept` header advertises JPEG XL. DataDome on forbes.com
    refuses that combination together with an en-US `Accept-Language`, so
    `DETHROTTLED_BROWSER_DISABLE_FEATURES` turns JPEG XL off by default.
  - Each browser context now takes the machine's language as its locale.
    With Chrome's own en-GB header, Reddit answered every read with a
    verification page; with the locale it reads.
  - Neither change cost any other measured site. A user-agent override that
    claims an older Chrome was measured and rejected: eBay returned 403 and
    LinkedIn 429.
- **Ladder.** A render 401/403 now escalates to the headed browser, which
  recovered Bloomberg Markets.
- **Search.** The `ddgs` fallback and `DETHROTTLED_WEB_ENGINES` are removed.
  DuckDuckGo is read over TLS, then by the browser worker, with SearXNG and
  the news sources as before.

## Guided Setup and DPR

[Guided Setup](GUIDED-SETUP.md) saves an override without starting services.
Keep the existing Compose project name and inspect the plan before applying it.
DPR jobs use `dpr-jobs.sqlite` in the API data volume. Active jobs become
interrupted after an API process restart and can be [resumed by the caller](DPR.md).

## State and backups

| Storage | Contents |
|---|---|
| dethrottled-data | Cache, corpus, retained documents/source files and jobs |
| dnb-state | Sensitive DNB checkpoints and browser operation journal |
| dnb-trust | Public DNB issuer key |
| browser-state | Checkpoints for the optional legacy browser |
| adblock-state | Last-good HaGeZi list, attribution, validators and worker observations |
| media-models | The optional speech model |
| adapter-state / host admission path | Public shared request admission |
| Registry bind / protected host path | Public bearer hashes and scopes |

Image weights live in `/opt/dethrottled/models`, not the data volume. Retain
model/source hashes, previous image tags, Compose/config files and registry
permissions before updates. Protect browser/login and collected source data.

For live SQLite backups use SQLite's backup API, not a lone copy of a database
with an active WAL. For a whole-volume archive, stop its writers first, archive
outside the checkout, restore on the destination and verify before deleting the
source. `docker compose down` preserves named volumes; `down -v` destroys them.
Check actual volume names rather than assuming a project prefix.

## Upgrade and rollback

Rebuild and recreate only changed services. Retain rollback image tags and
compatible data. Verify SearXNG pins when updating upstream images. The offline PDF
print utility retains its independently tested runtime; it does not run the
renderer HTTP server. Browser restarts lose live DOM/tabs but saved
checkpoints can restore selected state. Core restarts interrupt unfinished jobs;
committed rows remain and resume is explicit.

When adapter code/instructions change, install/restart the adapter too. Do not
assume changing a source file reloads a running process or remote plugin capture.
Verify `initialize.instructions` against the backend workflow hash and refresh
`tools/list`. Restarting unchanged adapters is not needed for a docs-only update.
Stale request leases can temporarily consume slots after a crash/restart.

Corpus v2 uses a durable background queue for the configured MiniLM/E5 models.
Check `/corpus/stats.index` for jobs, coverage, disk use and pending maintenance.
Its 90-day retention does not extend extraction or full-document cache lifetimes.
Run bounded local migration with `python -m dethrottled.corpus_migrate --limit 32`;
repeat batches, allowing the API worker to drain accepted jobs. Unknown legacy
visibility is skipped; inspect the counts rather than assuming old prefix
embeddings became full public documents. See [Corpus migration](CORPUS.md#migration-repair-and-rollback).
Schema 1 remains an explicit rollback and retains its supervised E5 backfill.
Setting `DETHROTTLED_MULTILINGUAL_CORPUS=0` disables E5 retrieval/indexing. Roll
back images and worker URLs together when required; do not delete data to roll
back code. Unknown external browser-operation outcomes remain inspect-before-retry.

## Architecture support

The base stack has historical paired x86_64/ARM64 measurements and CI native
build/start coverage. Buildx can target either architecture; cross-execution
needs binfmt/QEMU and is slower. Those checks do not certify every newer optional
worker, Mesa profile or external site's behavior. Validate the actual enabled
stack on its target host. See [evidence](EVIDENCE.md).

## Network and diagnostics

One component, three names: `dnb` is the Compose service and container (the
browser worker), `/v2/status` reports it as `workers.browser` (with `renderer`
for its rendering side), and `native` or `gate` is not a component at all but
its network lane (`DETHROTTLED_BROWSER_NETWORK`). `workers.browser` names all
three: `service: dnb` and `network_lane: native` (or `gate`).

The API binds host loopback by default and has no caller authentication. The
browser worker, SearXNG and optional parsing workers are private. Since 1.9.0 the
browser worker's public pages leave natively through its DNS filter (see Adblock
operations); `/v2/status` reports the lane as `workers.browser.network_lane`.
The optional HTML-to-PDF overlay currently publishes 8788 on all host interfaces;
review its mapping. Public adapters do not replace network egress isolation.

Inspect `/stats` for tier rest state, cache and headed/renderer admission; the
cache block reports `bytes`, `max_bytes` and the last expiry/eviction run.
Research has its own two-request semaphore. Optional workers expose private readiness and
metrics. Record exact URLs, expected facts, timestamps, input controls and raw
results; distinguish missing source evidence from a transport or limiter failure.

## Tor search door

The `tor` service is a Tor client (Alpine's C `tor`, about 50 MB of memory) for
one job: searching from other addresses when DuckDuckGo, Yahoo, Bing and the
browser's DuckDuckGo race have all refused this server's address. It asks two
onion services in turn, within one deadline:

1. **DuckDuckGo's onion** (its Lite page): real links and ten results, about 5 s.
   It shows no dates. Its circuit is kept between queries (building one is the
   slow part) and replaced after a refusal or failure. Its rows have their own
   family (`ddg-onion`), so its answer never lifts clearnet DuckDuckGo's cooldown.
2. **Brave Search's onion**, if DuckDuckGo's gave nothing: Brave's own index, with
   dates, but 8 to 60 s and hidden links (see Addresses). It limits each circuit
   after about three queries, so every query takes a fresh one.

- **On by default, idle in practice.** It is reached only after every other door
  has refused. Set `DETHROTTLED_TOR=0` (in `.env`, or the environment of
  `docker compose up -d` or `dethrottled stack up`) to switch it off: the API
  stops asking it and the container idles without connecting to Tor. Set it back
  to `1` (or remove it) to switch it on.
- **Never a dependency.** No service waits for it. While Tor connects (about
  3 s from saved state; 1 to 5 minutes the first time) the door reports
  `tor_bootstrapping`; if Tor is missing or blocked, `tor_unavailable`, skipped
  for 60 s. Searches go on to Google either way.
- **Onion-only.** The SOCKS port is published to no host port and refuses any
  destination that is not a `.onion` address (`OnionTrafficOnly` in
  `docker/tor/torrc`), so nothing in the stack can use it as a general proxy. The
  API asks two constant onion URLs, follows no redirect and verifies TLS. The
  container runs as an unprivileged user with a read-only root, no capabilities,
  256 MB of memory and 64 processes at most.
- **Rate limits.** A refused or rate-limited query is retried once on a new
  circuit (a fresh SOCKS username). A refusal on the fresh circuit too, or any
  other HTTP error, rests that provider for `DETHROTTLED_TOR_COOLDOWN` (600 s) or
  the `Retry-After` it sent, whichever is longer. Tor being unreachable is
  reported separately and never rests a provider. Two distinct queries run at once
  (`DETHROTTLED_TOR_CONCURRENCY`); identical ones share one request; a search
  stops at `DETHROTTLED_TOR_DEADLINE` (45 s). The caller does not wait that long
  when another engine has answered: past `DETHROTTLED_CHAIN_PATIENCE` (20 s) the
  search returns those rows with the web chain marked `capped`, and the door's
  answer, when it comes, is cached for the next search.
- **Addresses.** Brave's onion hides each result link behind a page that decodes
  it in script. The door takes the address Brave displays when it is one
  (`destination: {"method": "displayed_url", "inferred": true}`). The rest are
  matched to another engine's row by domain and title, as Google's throttled
  links are, or listed under `unresolved`; on 25 Nov 2026 30 of 54 results had an
  address.
- **Status.** `/v2/status` → `components.tor_search` reports Tor's bootstrap
  progress, uptime and version (read from its control socket) and, for each
  provider, its cooldown and since start-up its queries, success and rate-limit
  rates, mean, median and p95 latency, results contributed and last success. It never changes the overall
  `status` or `/ready`.

Measured 25 Nov 2026 from a residential address: over Tor exits, Bing answered
with decoys, Yahoo with 500, Startpage with a block page, MetaGer with a CAPTCHA
and Mojeek not at all. DuckDuckGo's onion answered 24 of 24 queries (5 to 29 s
on fresh circuits; 2.5 to 10 s on a kept circuit, ten in a row with no refusal);
Brave's onion answered 13 of 13 in 8 to 59 s. Arti, the Rust Tor client, has no distribution package
to pin, so the image uses C `tor`.

## Search upstream cooldowns

The core rests refused SearXNG engines for
`DETHROTTLED_ENGINE_REST_SECONDS` (default 1800 seconds). A sole selected engine
and an entirely blocked selection stay rested too; neither bypasses the timer.
The default DDG family additionally rests only after TLS Lite **and both** browser
Lite/HTML paths explicitly refuse in the same failed acquisition. A TLS-only refusal
still gets browser recovery. Repeated confirmed refusals use 30/60/120-second rests,
bounded by the existing engine-rest setting; a longer parsed TLS `Retry-After` is
honoured up to one day. Pacing intervals are unchanged. The state is persisted in
the existing engine-health file. After expiry, one default-family recovery is in
flight per API process; only a fresh successful DDG acquisition clears the state.
Cached choices remain readable and do not prove upstream recovery. Independent
The Bing and Yahoo doors (rested separately), Yandex, Mwmbl and explicitly configured non-DDG fallbacks remain eligible.

API-coordinated rest applies to its DDG acquisition chain and active-rest filtering
of explicitly requested SearXNG `duckduckgo` web. News engines are not automatically
classified as the same failure. Direct private browser-worker calls and separate API
processes do not share the process-local recovery guard; this is not a distributed
rate limiter. Ordinary timeouts/HTTP 500s do not by themselves trigger family rest.

SearXNG also has its own suspensions. The pinned image's measured defaults are
180 seconds for ordinary access-denied/429 responses and 3600 for CAPTCHA,
with longer Cloudflare/reCAPTCHA policies. These are separate layers.

The default Compose stack mounts a small SearXNG plugin that extends refusal
suspension when `Retry-After` specifies a longer delay, accepting seconds or
HTTP dates. Keep both plugin mounts and its settings entry together when
customizing Compose. Existing stronger suspension policies are preserved. A
source-installed Python API using an independently managed SearXNG does not
install that Compose plugin automatically.

A local cooldown expiring does not establish upstream recovery. Preserve the
next probe's actual status and usable results. In the recorded study Brave
still returned HTTP429 just over 30 minutes after its first refusal. Do not
repeatedly probe it per search. See the
[source-choice report](../evaluations/agent-search/results/2026-11-03/REPORT.md)
for effective settings and negative observations.

## Documentation parity

The API image includes `/app/README.md`, `/app/docs` and recorded evaluation
material at `/app/evaluations`. Current guides link to dated evidence rather than
mixing release notes into setup. Regenerate request references and check links
when source contracts change:

```sh
python scripts/docs_reference.py --check
python scripts/check_docs.py
```

Run these in an installed development environment, or the API image with a
checkout mounted. Rebuild/recreate the API to update its immutable documentation
copy; changing host Markdown alone does not update an existing container. Verify
file hashes and readability as its service user after promotion.

[Documentation home](README.md) · [Agent guide](AGENT-UPGRADES.md) · [API](API.md) · [Evidence](EVIDENCE.md)

## Adblock operations

The [native domain filter](ADBLOCK.md), introduced in 1.6.0, needs the updated API and browser
images plus a recreated SearXNG worker. Since 1.9.0 the browser worker applies it
in its DNS filter for public pages and in the CONNECT gate for scoped ones; its
blocks still count in the worker's `/stats` observation. Its `adblock-state` volume holds the
last working list and attribution; preserve it for offline restarts. Check each
worker observation in `/stats` rather than inferring coverage from API readiness.

### Interpreting discovery observations

Readiness observes real searches; it does not probe providers on status requests.
An observation older than 60 seconds becomes `availability="unknown"`, not a
confirmed outage. Inspect `observation_state` (`current`, `stale`, `unobserved`),
`last_observed_availability`, `age_seconds` and `upstream_status` together. Existing
boolean readiness fields remain conservative. Bing News is not requested by a
normal web search, so its false readiness flag alone is not a web-search failure.

Browser discovery accepts one or two validated source choices for narrow queries;
it does not require three results to declare success. Empty/challenge responses
still fail explicitly. Worker `/metrics` retains the last 20 failed searches'
provider/status/reason summaries and timings, without queries or page text.
API attempts preserve worker refusal reasons and service/queue timings. This
helps distinguish sparse results, upstream refusals and local admission failures;
it cannot guarantee that an intermittently refusing provider has recovered.

A headerless TLS-only DDG refusal can recover through Patchright automatically.
A server-supplied `Retry-After` on a refused/unavailable direct or browser
acquisition pauses further DDG-family acquisition; other providers and eligible cached results
remain usable. Expiry permits one recovery probe, not a claim of upstream recovery.
Empty DDG paths cannot turn earlier refusals into a genuine zero-result query.
The [live refusal test](../evaluations/ddg-recovery/results/2026-11-06/REPORT.md)
records the transport-ablation scope and remaining IP-wide blocking limit.

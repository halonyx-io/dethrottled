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

## Optional browser IPv6

On a Linux checkout using Docker Engine 28 or later and a Compose version
that supports `enable_ipv4`, the browser can use IPv6 alongside
the existing IPv4 service network. First verify the Docker host can reach an
IPv6-only HTTPS endpoint, for example with
`curl -6 -fsS -o /dev/null https://ipv6.google.com/`.

Before starting the worker, add the host's public IPv6 addresses and any
globally addressed internal networks to `DETHROTTLED_EGRESS_DENY` in your
deployment's environment. Keep any existing entries. These destinations may
otherwise be reachable through the container's default route. Keep the
browser's native network policy and the host's firewall in place.

```sh
docker compose -f docker-compose.yml -f docker-compose.browser-ipv6.yml up -d
```

Keep this overlay in the Compose file list for subsequent updates. Docker
allocates the IPv6 bridge subnet, and the overlay joins only the browser worker
to that bridge. Repeat the reachability check through `drive` using
`https://ipv6.google.com/` to verify IPv6 from the browser. Use
`docker compose -f docker-compose.yml up -d --no-deps dnb` to return the worker
to its base networking, adding any other overlays you normally use.

## Publishing a release

The canonical repository is `halonyx-io/dethrottled`. Prepare a pull request with
the version set by `python scripts/bump_version.py <version>` (the package,
`pyproject.toml`, the README's checkout line and PyPI badge, and every Compose image default; tests
fail when one disagrees), the README art rebuilt with `python scripts/build_readme_art.py
--fonts DIR --chrome PATH` (the hero and link card show the version; a test fails
until they do) and the release's entry in `src/dethrottled/changelog.py`,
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
hosts build it themselves; the ARM64 one holds Debian's Chromium. Only the
exact version is tagged (no `latest`), and the job fails rather than replace a
version that is already published.

Before anything is tagged, each pushed image is inventoried
(`scripts/collect_sources.py inventory`), and the job fails if it holds Google
Chrome, Chrome for Testing, Widevine, or a library bundled inside a Python wheel
that is missing from the script's `VENDORED` review. The `sources` job then
downloads, and checks against each archive's own hashes, the source package of
every Debian and Alpine package in every published image and the source
distribution of every Python package whose licence is not plainly permissive,
and pushes them with [ORAS](https://oras.land/) as
`ghcr.io/halonyx-io/dethrottled-sources:<version>`, one layer per file, so a
source package unchanged since an earlier release is stored once. It refuses to
replace a published version too. Only then does `image-tags` tag the images. CI builds all six on both architectures for
every pull request, so a release cannot be the first build. New packages on
GHCR start private: after the first release that publishes an image, set each
package's visibility to public in the organization's package settings, once
(`dethrottled-sources` included).
Verify each image after the release:

```sh
version=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
for image in api dnb tor formats media adapters; do
  docker buildx imagetools inspect "ghcr.io/halonyx-io/dethrottled-$image:$version"
  gh attestation verify "oci://ghcr.io/halonyx-io/dethrottled-$image:$version" --owner halonyx-io
done
```

Each image must list `linux/amd64` and `linux/arm64` (`dnb`: `linux/arm64`
only), and each attestation must verify. `oras manifest fetch
ghcr.io/halonyx-io/dethrottled-sources:$version` must succeed anonymously. Then
start a fresh managed stack from the published wheel in an empty directory and
confirm that `stack up` downloads every image and builds none (on AMD64,
all but `dnb`).

Verify the release workflow and PyPI version/download hashes after upload; a
GitHub release alone does not prove PyPI publication. Attach the tested wheel,
source archive and SHA256 manifest to the GitHub release. Updating source, a
GitHub release or PyPI never upgrades an already running Docker deployment.

A release is finished when, after deploying it and updating the product page,
this reports 0 findings:

```sh
python scripts/release_audit.py --published "$version" --api http://127.0.0.1:8787 \
  --adapter http://127.0.0.1:18184 --adapter http://127.0.0.1:18186 \
  --skill-copy "$HOME/agent/skills/dethrottled/SKILL.md"
```

Give one `--adapter` per deployed adapter and one `--skill-copy` per copy of
`SKILL-dethrottled.md` an agent keeps (the path above is an example).

It checks the GitHub release and its tag on `main`, the README on `main` (checkout
line and badge), the GitHub link card against `docs/assets/social-preview.png`,
PyPI (wheel and source archive), the MCP registry's latest version, every GHCR
image (anonymously pullable, the platforms `release.yml` publishes, attested), the
`dethrottled-sources` artifact (anonymously readable, with `SOURCES.json`), the
product page, the deployed API and adapters, and each skill copy against the
skill the API serves. If the link card changed, upload the PNG under the
repository's Settings > General > Social preview; `scripts/build_readme_art.py
--chrome PATH` renders it, and a test fails when it and the SVG disagree.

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

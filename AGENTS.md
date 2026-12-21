# Working on dethrottled

This file is for anyone changing this repository, human or AI. To *use* the
engine from an agent, read [SKILL-dethrottled.md](SKILL-dethrottled.md) and the
[client playbook](docs/AGENT-PLAYBOOK.md) instead. The person you are working
for sets the task; this file sets the house rules.

## What lives where

| Path | What it is |
|---|---|
| `src/dethrottled/server.py` | The FastAPI app: every route, request shaping and response assembly |
| `src/dethrottled/fetch.py` | The acquisition ladder (direct, TLS, render, headed), the TLS race, tier resting and cache lifetimes |
| `src/dethrottled/sites.py` | The one place for per-site choices: measured starting steps and official keyless API readers (Stack Exchange, GitHub, GitLab, Bluesky, Mastodon, the Internet Archive and others), each falling back to the full ladder |
| `src/dethrottled/waymarks.py` | Learned per-site skips and known walls (public hosts only, keyed hashes) |
| `src/dethrottled/extract.py` | HTML extraction: extractor choice, completeness checks, page metadata and dates |
| `src/dethrottled/pdf.py`, `documents.py`, `formats.py`, `ocr.py` | Document reading: PDFs on PDFium (text in reading order, ruled tables), Office, OpenDocument and EPUB, archives, mixed formats and Tesseract OCR |
| `src/dethrottled/readplan.py` | Automatic browser recovery for incomplete reads |
| `src/dethrottled/search.py`, `discovery.py`, `tor.py`, `rank.py`, `rerank.py` | Discovery: the web chain and its direct doors (`discovery.py`), the onion doors over Tor (`tor.py`), supplements, merging, ranking and the local reranker |
| `src/dethrottled/engine_policy.py` | Per-profile engine order with evidence-based demotion (news) |
| `src/dethrottled/dedupe.py`, `urls.py` | Shared URL and content identity, and duplicate merging |
| `src/dethrottled/signals.py`, `wayback.py` | Dates (and Internet Archive first-capture leads, off by default), source and page types, fetch relevance |
| `src/dethrottled/research.py` | Bounded evidence bundles |
| `src/dethrottled/corpus*.py` | Corpus v2: storage, indexing, retrieval and support checks |
| `src/dethrottled/dpr*.py`, `jobs.py` | Durable batch reads and fetch jobs |
| `browser-search/service.py` | Browser worker: search, `/drive` actions, settling and read-session lifetimes |
| `experiments/dnb/` | DNB: the production browser service (rendering, scope, delegation) |
| `adapters/`, `src/dethrottled/mcp_adapter.py` | The MCP tools (`mcp_adapter.py`: Streamable HTTP with bearer auth in the adapters image, stdio as `dethrottled mcp`) and the REST gateway (`adapters/rest_gateway.py`, shipped as `public_gateway`). Both validate requests themselves, separately from the API's models |
| `docker-compose*.yml` | The default stack and optional overlays |
| `evaluations/` | Dated measurements, release gates and their fixtures |
| `docs/` | Current guides, generated references and the documentation inventory |

## Ground rules

- **Find out what is actually there first.** Read `git status`, local
  instructions and the code you will touch. Leave unrelated and untracked work
  alone. A checkout, an installed package, a running API and an adapter can each
  be a different version; check `/health` and `/v2/capabilities` on a running
  service before reasoning about it.
- **Keyless stays keyless.** The default stack must work with no account, API
  key, model API or paid service. Optional providers stay explicit opt-ins. Do
  not reintroduce a hosted-reader fallback.
- **Search is a compact menu.** Ten choices from the web chain (DDG Lite, then
  Yahoo's and Bing's pages read directly, then the browser, then DuckDuckGo's
  and Brave's onions over Tor, Google last), at most
  three per supplementary engine (Yahoo, Yandex, Mwmbl) and six supplements in
  total, one after every three primary rows, fifteen unique URLs. DDG, Bing and Yahoo share mostly one index: they are
  alternative doors, not independent votes. No search route may need an API key. Changing these
  bounds or the ranking policy needs a stated reason and a measurement. The news
  profile's news-first order is one such measured exception
  (`evaluations/news-profile`).
- **Never turn a failure into a success.** HTTP 200, a completed browser step
  and readable text are three different things. Keep failed, thin and suspect
  outcomes, warnings, provenance, partial and truncated flags, document handles
  and continuation steps intact.
- **Per-host problems stay per-host.** One site's 403, challenge or timeout must
  not disable a tier for other sites. Only a shared service that is itself busy
  or unreachable may be rested (see `_RESTABLE_TIERS` and `_service_refusal` in
  `fetch.py`).
- **Documented fields are tested on the wire.** A response field or header the API
  guide documents is marked there (`<!-- wire-fields NAME: ... -->`), and
  `tests/test_documented_fields.py` fails when a fixture response lacks it. Mark
  new fields when you document them, and add a fixture for a new NAME.
- **Transports differ on purpose.** A new REST field is not automatically an MCP
  argument. When exposing something remotely, update adapter validation,
  namespaces and contracts together. The REST gateway checks bodies itself: a
  field the API accepts can still be rejected there (once, `url` reached the API
  and MCP while the gateway kept refusing it). Extend `scripts/verify_adapter.py`,
  which drives both adapters against a stand-in backend, whenever a contract
  changes.
- **Corpus sharing is narrow.** Only explicitly eligible public evidence enters
  Corpus v2, for 90 days, separate from search, extraction and document caches.
  Its support checks are not answer verification.
- **Browser actions have side effects.** Respect caller scope, public-target
  checks, render and OCR restrictions and operation-ID retry semantics.
- **What the server learns stays private.** Learned records (waymarks, domain
  health, engine policy) hold public hosts or engine names only, never paths,
  content or callers; hosts on disk are keyed hashes. Remote callers see counts,
  not domains. A waymark built by one caller must not change another caller's
  reads until a second caller corroborates it.
- **Site-specific code lives in `sites.py`, nowhere else.** A pin or API reader
  needs a measurement behind it, must fall back to the full ladder, and must
  use an official or public endpoint. Nothing that defeats a site's bot
  protection (challenges, CAPTCHAs, paywalls) belongs in this repository.
- **Check a dependency's licence before adding it.** The package's required
  dependencies stay permissive, and nothing under the AGPL is imported into
  dethrottled's process. Anything copyleft, or anything with an
  attribution clause, goes into [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)
  in the same change; `scripts/license_inventory.py` lists what the built
  images actually contain, and `scripts/collect_sources.py` (run by CI and by
  the release before it tags an image) refuses an image holding a Google
  browser, Widevine or a wheel-bundled library missing from its `VENDORED`
  review, and publishes every image's corresponding source as
  `dethrottled-sources`. Patchright's own "chromium" download is Google's Chrome
  for Testing with Widevine: never install it in an image. A published image
  must not contain software we may not redistribute: the AMD64 browser image
  holds Google Chrome, so it is never published (the `images` job in
  `release.yml` excludes it).
- **No private infrastructure in the tree.** No credentials, browser storage,
  private hostnames or private addresses in code, tests, fixtures or docs. CI
  rejects private IPv4 addresses anywhere in the tree, tests included (see the
  `no-secrets` job); use a name such as `intranet.lan` instead. Describe hardware by architecture and measured specification.

## Verify a change

Run focused tests while you work, then the full set before you call it done.

```sh
python -m pytest -q -m "not network"
ruff check .
python scripts/docs_reference.py --check
python scripts/documentation_inventory.py --check
python scripts/check_agent_docs.py
python scripts/check_docs.py
python evaluations/corpus-v2/verify.py
python evaluations/search-policy/verify.py
python scripts/release_audit.py
```

The adapter verifier runs inside the adapters image, with no network (use IP
literals for public URLs in it):

```sh
docker run --rm --network none -v "$PWD/scripts/verify_adapter.py:/app/verify_adapter.py:ro" \
  dethrottled-adapters:dev python /app/verify_adapter.py
```

The DNB and browser-worker tests need the DNB image's dependencies (CI runs them
in the image it builds, on AMD64 with Chrome and ARM64 with Chromium):

```sh
docker build -f browser-search/Dockerfile --target dnb -t dethrottled-dnb:dev .
docker run --rm -v "$PWD:/repo:ro" --entrypoint sh dethrottled-dnb:dev -c \
  'cp -r /app /tmp/w && cp /repo/experiments/dnb/*.py /repo/browser-search/*.py /tmp/w/ &&
   cd /tmp/w && pip install -q --target /tmp/p pytest &&
   PYTHONPATH=/tmp/p:/tmp/w:/repo/src python -m pytest -q test_*.py'
```

Changes to fetching, rendering, recovery or the browser should also pass the
release gates, which CI runs on AMD64 and ARM64. They start a throwaway stack
under a random project name and remove it afterwards:

```sh
python3 evaluations/release/compose-check.py --out /tmp/release-gates
```

Things that catch people out:

- `scripts/release_audit.py` fails when a version disagrees, when the code reads
  a `DETHROTTLED_*` setting that `docs/CONFIGURATION.md` lacks (or documents one
  nothing reads), when `/v2/status` drops a field a worker reports, or when a
  guide names a response field that no recorded response has. Fix the code or
  the doc; there is no list of exceptions. Before a release, rerun it with
  `--candidate <version>` beside a running stack: it runs CI's image
  self-checks offline (pinned dependencies, `pip check`, packaged docs), starts the built API
  and adapter images, records every response shape (API, MCP, REST, rare
  states) and removes them again. A new package dependency also needs its
  closure pinned in `requirements/docker-py312.txt`, or the API image lacks it.
- A release is not finished at the tag. `scripts/release_audit.py --published
  <version>` checks every published artifact (GitHub, PyPI, the MCP registry, each
  GHCR image, the README on `main`, the link card, the product page) and the
  deployed service and skill copies; it must report 0 (see
  [operations](docs/OPERATIONS.md#publishing-a-release)).
- `check_docs.py` validates every `curl` body in the guides against the real
  request models, and requires the README's `This checkout is **X**` line to match
  the package version.
- A new top-level Markdown file must be listed in the Dockerfile's two root
  `COPY` lines, `.dockerignore`, `MANIFEST.in` and `setup.py`'s `FILES`;
  `tests/test_root_docs_packaged.py` fails until it is.
- The documentation inventory is generated from Git's tracked files. `git add` a
  new file, then run `python scripts/documentation_inventory.py` to regenerate it.
- Generated references (`docs/HTTP-REFERENCE.md`, `docs/MCP-REFERENCE.md`) come
  from `scripts/docs_reference.py`; never edit them by hand.
- Release-gate fixtures encode assumptions about what the renderer can and
  cannot do. If you make the renderer more capable, a gate may need a fixture
  the renderer still cannot solve, not a weaker assertion.
- The README images are built by `scripts/build_readme_art.py` from the Halonyx
  style kit fonts; `scripts/build_showcase.py` builds the architecture and
  profile diagrams.

## Measure honestly

- Separate a code cleanup, a faster helper, an end-to-end latency gain and a
  retrieval-quality gain. Claim only what a retained measurement shows.
- Live sites vary from minute to minute. Compare against a control run in the
  same window, and recheck a regression before believing it.
- Measure cold. Repeating the queries or URLs of an earlier run measures warm
  caches (DNS, search and extraction), not the change. Use new queries, and
  alternate versions within one window.
- Keep failures and negative results. Never rewrite evidence to make a change
  look better; a measured "this did not help" is worth recording.

## Documentation and delivery

- Read [documentation maintenance](docs/DOCUMENTATION-MAINTENANCE.md) and use its
  change-impact matrix, not just the page nearest the code you changed.
- Current guides describe present behaviour. Dated reports record what was
  observed at the time; do not update their version numbers.
- Update the README, client instructions, configuration, public access and
  generated references whenever a change affects them.
- Publishing and deploying need the maintainer's explicit go-ahead. Prepare and
  verify everything first, so the approval is the last step.
- Never overwrite a published version or move an existing tag. Follow
  [operations](docs/OPERATIONS.md) for CI, publication, artifact hashes and
  rollout, then verify the published artifacts and the running service's
  identity.

# Quick start for people, scripts and applications

Dethrottled works with curl, Python, scheduled scripts and ordinary applications.
An AI agent is one client choice, not a prerequisite. The API returns source
choices and extracted evidence; your program decides what to display or act on.

## Get the complete local engine

The same HTTP API serves agents and ordinary applications. Corpus v2 can reuse
previously indexed public evidence without a model API or an AI client; see the
[corpus guide](CORPUS.md) for lexical queries and optional semantic retrieval.

Install Python 3.10+ and a running Docker Engine with Compose v2+. Managed workers
use Linux containers on native AMD64 or ARM64; Docker Desktop must select Linux
containers. See [tested requirements](REQUIREMENTS.md) before provisioning storage.
Git checkout operators with working public IPv6 can add the
[browser IPv6 overlay](OPERATIONS.md#optional-browser-ipv6).

On Linux/macOS:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade dethrottled
dethrottled stack up
dethrottled stack status
```

On Windows PowerShell, the equivalent environment/install commands are:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade dethrottled
.\.venv\Scripts\dethrottled.exe stack up
.\.venv\Scripts\dethrottled.exe stack status
```

The package includes matching deployment sources; no Git clone is required.
Installation alone starts nothing and downloads no models. Explicit startup
downloads the release's prebuilt images (about 5 GB on disk; any that cannot be
downloaded are built, which takes longer, and on AMD64 the browser image, which
contains Google Chrome, is always built locally). The default starts the API, DNB
browser, SearXNG, the format reader and Tor (the last search fallback; Lite
leaves it out). The first start needs network/disk/time;
read the reported failure or initialization state rather than assuming a hang.

This is the **Full** stack: background corpus indexing (MiniLM and multilingual
E5) and the Tor fallback are on, and the reranker is off. **Lite** leaves out
indexing, E5, the reranker and Tor to save memory, and keeps the same API and
MCP tools:

```sh
dethrottled stack up --lite
```

A later `stack up` keeps the shape; `stack up --full` switches back.
[Requirements](REQUIREMENTS.md#full-and-lite) compares the two with measured
figures. To size either to your machine (render slots, threads, GPU, browser
network), run [Guided Setup](GUIDED-SETUP.md): `dethrottled stack configure`. For lists of public URLs, use [DPR](DPR.md) to submit a durable
batch and export its evidence.

Add speech-to-text for audio and video:

```sh
dethrottled stack up --profile media
```

Its model can download on first use. PDF text, tables and OCR are in every
profile. These are worker profiles, distinct from search/read
profiles in API requests. Status distinguishes ready, initializing and unavailable.

The normal API is `http://127.0.0.1:8787`. If that port is already used, create an
isolated installation and use its chosen URL in the examples:

```sh
dethrottled stack up --project my-web-tools --port 8790
dethrottled stack status --project my-web-tools
```

No system packages, privileges or firewall changes are silently applied. For
remote clients use the [authenticated public adapters](PUBLIC-ACCESS.md); do not
publish the raw API to an untrusted network.

## Search from a terminal

With the default local port:

```sh
curl -sS http://127.0.0.1:8787/v2/search \
  -H 'Content-Type: application/json' \
  -d '{"query":"Python sqlite3 backup documentation","limit":5,"profile":"web"}'
```

This returns a diagnostic envelope with source candidates and attempt information.
The menu is bounded; it is not a generated answer. `/search` provides the simpler
legacy array. Upstream providers can fail or return irrelevant choices; read the
source you select rather than trusting a title/snippet.

## Read a URL you already know

```sh
curl -sS http://127.0.0.1:8787/fetch \
  -H 'Content-Type: application/json' \
  -d '{"urls":["https://docs.python.org/3/library/sqlite3.html"],"focus":"backing up a database","max_chars":4000}'
```

Inspect `quality`, `warnings`, `source_partial`, `truncated`, content and provenance.
Keep the returned `document_id` if you need another range or a later focused read.
HTTP 200 alone is not proof of useful evidence. A blocked/partial result remains an
explicit result your application must handle.

## Call it from ordinary Python

Save this as `read_source.py`. It uses only the Python standard library on the
client and talks to the already running engine:

```python
import json
from urllib.request import Request, urlopen

BASE_URL = "http://127.0.0.1:8787"
payload = {
    "urls": ["https://docs.python.org/3/library/sqlite3.html"],
    "focus": "backing up a database",
    "max_chars": 4000,
}
request = Request(
    BASE_URL + "/fetch",
    data=json.dumps(payload).encode("utf-8"),
    headers={"Content-Type": "application/json"},
)
with urlopen(request, timeout=120) as response:
    rows = json.load(response)
for row in rows:
    print("quality:", row.get("quality"))
    print("warnings:", row.get("warnings", []))
    print("document:", row.get("document_id"))
    print(row.get("content", ""))
```

```sh
python read_source.py
```

A production script should also handle HTTP/time-out errors, 429 retry hints and
failed/partial content. It can store document IDs and fetch another range later.
This is useful for a scheduled document watcher, a local source browser or an
application ingestion step without any LLM dependency. A watcher needs its own
schedule/state/change comparison; Dethrottled does not create one automatically.

## Choose another workflow

| Need | Operation |
|---|---|
| Search then read selected pages in one request | `/search-and-fetch` |
| Multi-source evidence bundle | `/research` |
| Bounded same-site collection | `/site/crawl` |
| Read a retained document/range | `/documents/read` |
| Inspect document blocks/tables | `/documents/structure` |
| Click, fill, export or inspect a browser page | `/drive` |
| Run slow reads asynchronously | `/jobs/fetch`, then `/jobs/read` |

`/docs` offers the raw API's interactive reference; `/openapi.json` supplies the
machine-readable schema. See the [API guide](API.md), [exact request fields](HTTP-REFERENCE.md)
and [agent/client playbook](AGENT-PLAYBOOK.md) for controls and continuations.

## Connect an MCP client

`dethrottled mcp` serves the same ten MCP tools as the authenticated adapter, over
stdio, for your own MCP client. Most clients take a command; with `uvx` there is
nothing to install first:

```json
{"mcpServers": {"dethrottled": {"command": "uvx", "args": ["dethrottled", "mcp"]}}}
```

In Claude Code, the same command:

```sh
claude mcp add dethrottled -- uvx dethrottled mcp
```

Or, with the package installed (`pip install dethrottled`), run `dethrottled mcp`.
The tools need a running stack to talk to (see the top of this page).

It calls the API at `http://127.0.0.1:8787` (or `--url`, or `DETHROTTLED_URL`) as
the local caller. Fetch, crawl, drive and document reads still accept public
targets only, as through the remote adapter, so a page an agent reads cannot steer
it into your private network. `--tools core` keeps six tools (search, fetch, research, document, drive and
server_info). To use a REST
gateway on another machine, pass its HTTPS address as `--url` and the bearer in
`DETHROTTLED_TOKEN`; the gateway's scopes then apply. A token is never sent over
plain HTTP to another machine.

## Shutdown and updates

```sh
dethrottled stack down
```

Down preserves data volumes and downloaded models. For a named installation use
`--project my-web-tools` consistently. To update the managed engine, upgrade the
Python package and run `stack up` explicitly; upgrading a package alone does not
replace running containers. `stack up` downloads the new release's prebuilt
images; `stack up --build` builds every image from the bundled sources
instead. Back up data before operational upgrades.

Profile changes add/update services. To remove previously enabled optional workers,
use down then up with the desired smaller profile, retaining the data volumes.
The managed stack is separate from an existing Git-checkout Compose project.

## Smaller Python-only installation

If you deliberately want only a standalone server/library:

```sh
python -m pip install dethrottled
dethrottled --host 127.0.0.1 --port 8791
```

The standalone command starts the Python server. Use `dethrottled stack up`
to launch the DNB browser, SearXNG, the format worker and Tor.
Optional Python extras add libraries, not those services or system converters.
Use the complete managed stack for the broad default engine. Direct library calls
are also available; their return shape differs from HTTP (`text`/`ok` versus HTTP
`content`/`quality`). See [Python capabilities](PYTHON.md).

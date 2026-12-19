# Security policy

This file replaces the Halonyx organization's security policy for dethrottled
and keeps its terms.

## Reporting a vulnerability

Please report security problems privately, not in a public issue:

- Use **Report a vulnerability** on this repository's
  [Security tab](https://github.com/halonyx-io/dethrottled/security) (GitHub
  private vulnerability reporting), or
- email **david@halonyx.io** with "Security" in the subject.

Include what you found, the version or commit (`GET /health` reports the
version), how the service is deployed (raw API, REST adapter, MCP adapter,
behind which proxy), the steps to reproduce it and the impact you expect. A
proof of concept helps, but please test only against your own installation and
data. Remove bearer tokens, cookies and private hostnames before sending
anything.

## What to expect

- An acknowledgement within 7 days.
- An assessment and, for a confirmed issue, a plan for a fix. We will keep you
  updated until it is resolved.
- Credit in the release notes when the fix ships, unless you prefer not to be
  named.

## Supported versions

Fixes go into the latest release. Older releases are not patched; upgrade to the
latest version to receive security fixes.

## Scope

In scope, for example:

- a way around the REST or MCP adapters' authentication, scopes, admission or
  network policy, including a revoked bearer that still works;
- the browser or a read reaching a non-public target (private network,
  loopback, link-local or cloud metadata addresses) when the request or the
  server settings do not allow it;
- one caller reading another caller's private documents, sessions or evidence;
- learned records or remote responses exposing paths, page content, callers or
  domain names beyond what is documented below.

Out of scope:

- the raw API being unauthenticated: that is by design (see below);
- a site's bot protection stopping a read (see the last section);
- problems that need an operator to change a default the documentation warns
  about, such as exposing the raw API or setting `DETHROTTLED_ALLOW_LINK_LOCAL=1`.

## How the stack is meant to be deployed

### The raw API is unauthenticated

The raw API (port 8787, bound to `127.0.0.1` by default) has no authentication.
It is a service for a trusted network: keep it on loopback or a private container
network. A TLS reverse proxy in front of it does not make it safe to expose. See
[public access](docs/PUBLIC-ACCESS.md).

### Remote callers go through the adapters

The optional REST and MCP adapters add what the raw API lacks:

- **Bearer authentication.** Bearers are registered with
  `scripts/access-tokens.py`, which stores only each bearer's SHA-256 hash and
  never generates or prints one. There is no shipped public bearer.
- **Scopes.** `web`, `drive` and `corpus`. `/drive` needs `drive`, `/corpus/`
  routes need `corpus`, everything else needs `web`; indexing public job evidence
  also needs `corpus`.
- **Shared admission.** By default three concurrent requests per bearer, eight
  globally and 120 requests per minute per bearer, shared by both adapters
  (`DETHROTTLED_CLIENT_CONCURRENCY`, `DETHROTTLED_GLOBAL_CONCURRENCY`,
  `DETHROTTLED_REQUESTS_PER_MINUTE`).
- **Revocation.** Mark a bearer revoked in the registry with
  `scripts/access-tokens.py`. Host-managed adapters reload the registry on later
  requests and fail closed on an unreadable or invalid registry. In the container
  overlay the registry is a file bind mount, so recreate the API and both
  adapters after editing it, at once for a revocation. Revocation does not cancel
  work already admitted.
- **Public targets only.** The adapters inject the public-target policy and the
  caller's evidence namespace; a caller cannot choose another identity's
  namespace through arguments. Private-network targets are refused.

Direct and TLS redirects and headed subrequests also receive public-target
checks. This is not full DNS pinning or complete browser egress containment:
keep appropriate network isolation around the stack.

## Browser operation (`/drive`)

`/drive` operates a real headed browser through bounded actions. It does not
evaluate arbitrary JavaScript. See [browser operation](docs/DRIVE.md).

- **Public targets and the egress firewall.** In the default `native` network
  lane the public browser runs as its own user, which an nftables egress firewall
  confines to public addresses and the worker's DNS filter; the filter never
  returns a private address. The firewall is loaded and verified at start, and
  the worker refuses to start if it cannot be. Private-network reads and host
  allowlists run in a second browser that can reach only the worker's CONNECT
  gate. Link-local addresses and cloud metadata services are refused by every
  read unless an operator sets `DETHROTTLED_ALLOW_LINK_LOCAL=1`, and the browser
  worker's firewall refuses them even then. See `DETHROTTLED_BROWSER_NETWORK` in
  [configuration](docs/CONFIGURATION.md).
- **`allowed_hosts`.** Set at session creation. The allowlist and public-target
  policy cannot be broadened when a session is reused. Top-level and popup
  navigation stay within scope; a public subframe may load, but that grants no
  locator access to an out-of-scope frame.
- **Canaries.** Optional, unpredictable `canaries` tell visible reflection of a
  value apart from execution signals (dialogs, console, page errors, title). They
  are inspection controls, not a defence.
- **Operation IDs.** With an explicit session and `operation_id`, an identical
  completed operation replays its saved result and a changed payload conflicts.
  Completed entries expire after 24 hours; running and unknown entries are kept
  for up to seven days. An interrupted operation may need the external state
  inspected before acting again: browser actions have side effects.
- **Render and OCR restrictions.** Explicit render and OCR restrictions in a
  request stay in force during automatic recovery.
- **Sensitive state.** A checkpoint stores browser state (cookies, storage)
  locally for up to 24 hours and is deleted when its session closes. Automatic
  fetch recovery keeps its own per-caller, per-host browser identities and does
  not share their cookies between clients.

## What the server learns stays private

Learned records hold public hosts or engine names only, never paths, page
content or callers:

- **Waymarks** (learned per-site skips and known walls) store hosts as keyed
  hashes (HMAC with a per-install secret, `waymarks.key`). One caller's record
  changes another caller's reads only once a second caller has seen the same.
- **Domain health** learns which domains yield text.
- **Engine policy** keeps engine names and counts only.

Domain names in `/stats` `domain_health` are shown only to the local operator;
adapter callers see counts. Deleting `waymarks.json`, `waymarks.key` or
`engine-policy.json` only resets what was learned.

## Corpus sharing is narrow

Corpus v2 admits only explicitly public, stateless acquisitions. Local fetches
with `public_only=false`, private or authenticated content, cookie-backed
interactive reads and credential-bearing URLs are not shared automatically.
Passages are kept for 90 days after their source was last admitted, separate
from search, extraction and document caches. Corpus support checks are retrieval
heuristics, not answer verification. See [corpus](docs/CORPUS.md).

## Bot protection

Dethrottled does no CAPTCHA solving and uses no proxy networks or paid unblocking
services; code that defeats a site's bot protection (challenges, CAPTCHAs,
paywalls) does not belong in this repository. A report that a site's protection
stops a read is not a vulnerability: the response reports the refusal (for
`/drive`, `access.status` distinguishes `challenge`, `login_required` and
`http_error`).

# Dethrottled documentation

Use these pages to install Dethrottled, connect an agent and obtain inspectable
web evidence. They describe the current implementation on this branch. Runtime
capabilities are authoritative for an installation: optional workers, model
assets and public adapters may differ.

## Choose a starting point

| Your task | Start here | Continue with |
|---|---|---|
| First install or non-model application | [Quick start](QUICKSTART.md) | [Python](PYTHON.md), [HTTP API](API.md) |
| Connect an agent | [Client playbook](AGENT-PLAYBOOK.md), [agent skill](../SKILL-dethrottled.md) | [MCP reference](MCP-REFERENCE.md), [public adapters](PUBLIC-ACCESS.md) |
| Request broader coverage | [Limits and continuation](LIMITS.md) | [Agent integration](AGENT-UPGRADES.md) |
| Read a source or file | [Reading and evidence](DEPENDABLE-WORKFLOWS.md) | [HTTP API](API.md), [browser operation](DRIVE.md) |
| Understand automatic escalation | [Read planner](READ-PLANNER.md) | [Agent integration](AGENT-UPGRADES.md), [evidence](EVIDENCE.md) |
| Install or extend the stack | [Python and managed installation](PYTHON.md) | [Requirements](REQUIREMENTS.md), [configuration](CONFIGURATION.md) |
| Run a list of URLs from a script | [DPR](DPR.md) | [HTTP reference](HTTP-REFERENCE.md) |
| Choose machine-specific settings | [Guided Setup](GUIDED-SETUP.md) | [Configuration](CONFIGURATION.md) |
| Call from application code | [HTTP API](API.md) | [Request reference](HTTP-REFERENCE.md), [Python API](PYTHON.md) |
| Manage ad/tracker filtering | [Native adblock](ADBLOCK.md) | [Measurements](../evaluations/adblock/README.md) |
| Assess capabilities and quality | [Feature inventory](FEATURES.md) | [Evidence and limits](EVIDENCE.md) |
| Compare with other tools | [How dethrottled compares](COMPARISON.md) | [Read benchmark](../evaluations/benchmarks-2026-12/README.md), [capabilities](../evaluations/benchmarks-2026-12/CAPABILITIES.md) |
| See what changed between releases | [Changelog](CHANGELOG.md) (also `GET /v2/changelog`) | [Operations](OPERATIONS.md) |
| Print supplied HTML as PDF | [HTML-to-PDF worker](PDF_WORKER.md) | [Configuration](CONFIGURATION.md) |
| Reuse shared public evidence | [Corpus v2](CORPUS.md) | [Measured comparison](../evaluations/corpus-v2/results/2026-11-05/REPORT.md), [client playbook](AGENT-PLAYBOOK.md) |

## Contribute and maintain

Read [repository instructions](../AGENTS.md), [documentation maintenance](DOCUMENTATION-MAINTENANCE.md)
and the [tracked inventory](DOCUMENTATION-INVENTORY.md) before changing behaviour or published claims.
The [integration details](AGENT-UPGRADES.md) complement the client playbook.
[Third-party notices](../THIRD-PARTY-NOTICES.md) list the copyleft components, their
obligations and the required attributions.

## Understand the result

Search returns candidates, fetch returns extracted evidence, research assembles
sources, and drive operates a browser. None verifies that a proposition is true.
A normal read can be incomplete or irrelevant. Preserve provenance, warnings,
partial/truncation flags and continuation handles until the agent has enough
support for its answer.

The raw API is local and unauthenticated. REST/MCP adapters add public identity,
policy and shared admission; they are optional services, not built-in API
routes. Base Compose includes the API, DNB, SearXNG, the format reader and Tor
(the last search fallback, left out by the Light setup). Speech uses an
automatically connected profile; public adapters use an overlay.

[Benchmarks](BENCHMARKS.md) collects the comparison, speed and two-device measurements.
The [1.0 release gates](ONE-ZERO.md) record what 1.0 measured and shipped; they are
history, not a description of the current stack.

## Current guides and historical evidence

Guides explain present behavior. [Evidence](EVIDENCE.md) indexes dated reports,
frozen protocols and raw results. Those reports retain the configuration and
limits observed at the time; their release-specific details are not setup
instructions for the latest code. The repository has no separate GitHub Pages
site configured; GitHub renders these Markdown pages directly.

[Documentation home](README.md) · [Agent guide](AGENT-UPGRADES.md) · [API](API.md) · [Evidence](EVIDENCE.md)

Read [Corpus v2](CORPUS.md) for visibility,
coverage, resource bounds, migration, and rollback.

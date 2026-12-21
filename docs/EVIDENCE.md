# Evidence and known limits

Use this page to assess what has actually been measured. Current guides describe
present behavior; the reports below retain their recorded versions, protocols
and failures. Neither a health check nor a passing fixture establishes universal
web access, answer correctness or superiority over paid services.

Current source-menu policy follows the [expanded ranking evaluation](../evaluations/search-policy/results/2026-11-03/REPORT.md):
ten web-chain choices, Yandex/Mwmbl supplements of at most three each and fifteen unique
choices total. Research has a separate 24-candidate/20-source ceiling. Earlier
larger-pool measurements remain historical evidence. The news profile's order
follows the [news-profile evaluation](../evaluations/news-profile/results/2026-11-14/REPORT.md).

## Recorded evaluations

| Scope | Report and raw data | Interpretation |
|---|---|---|
| Comparison with other tools (1.12.0) | [Scorecard](COMPARISON.md), [blind read benchmark](../evaluations/benchmarks-2026-12/README.md), [capabilities](../evaluations/benchmarks-2026-12/CAPABILITIES.md) | Five free tools, 50 fixed pages, two rounds, fixed checks plus a blind judge (DeepSeek); dethrottled 1.12.0: 74 correct of 100, 6 false successes in the original run and 2 in the same-day rerun after the wall fix; written and run by the maintainer |
| A frontier agent with and without dethrottled (1.12.0) | [Agent comparison](../evaluations/benchmarks-2026-12/README.md) | Claude Code, 20 fixed tasks, built-in web tools against dethrottled, graded blind; one model, one run each, so small differences are not significant |
| Agent legwork and the cost of a correct answer (1.14.0) | [Report](../evaluations/agent-legwork-2026-12/README.md) | Claude Code, 16 frozen tasks weighted to PDFs, office files and heavy pages, every tool call recorded, graded blind; round 1: dethrottled 16 of 16 at $0.097 per correct answer, built-in tools 13 of 16 at $0.116; built-ins about half the price on easy lookups; deferring every tool definition cost an extra turn per task, so 1.14.0 always loads three |
| Speed without regression (1.12.0) | [Report](../evaluations/speed-2026-12/README.md) | 38 fixed pages and 20 queries, alternated A/B; fetch median 965 → 772 ms and p90 5.8 → 3.0 s with no result worse; search unchanged (its median moved within engine variance); rejected changes kept |
| MCP context cost (1.12.0, 1.13.1) | [Report](../evaluations/mcp-tool-cost/README.md) | Tokens per session by profile: full 10,111 → 5,375, core 7,033 → 4,098 in 1.12.0; 5,575 and 4,253 in 1.13.1, which states every argument bound (characters / 4, an estimate) |
| API efficiency and the Light shape | [1.11.3 report](../evaluations/efficiency/results/2026-12-19/REPORT.md), [method](../evaluations/efficiency/README.md) | Seven configurations, two allocator options and a fresh Light stack; most options showed no gain; found the slow-download bug fixed in 1.11.4 |
| Full and Lite memory, int8 E5 (1.14.0) | [Stacks](../evaluations/efficiency/README.md), [embeddings report](../evaluations/efficiency/results/2026-12-21-embeddings/REPORT.md) | Whole fresh stacks on x86-64 and ARM64: Full 1.0–1.4 GiB idle, 2.2–3.4 GiB after reads; Lite 1.0–1.3 and 1.4–2.2 GiB. Five embedding models on 11 languages: no lighter model kept E5's accuracy; int8 E5 costs about 1% MRR for 28% (x86-64) to 100% (ARM64) faster indexing and about 320 MiB less |
| Reranker quality | [1.11.3 blind test](../evaluations/rerank-shortlist/README.md) | 60 fresh queries: Ettin 13, provider 11, 4 ties; no measurable gain, so off by default from 1.11.4; judge verdicts are a proxy |
| First comparison (1.11.3) | [Five pages, two rounds](../evaluations/comparison-2026-12/README.md) | Beside Jina Reader, Crawl4AI and Playwright MCP; a snapshot, replaced by the 1.12.0 benchmark |
| News profile and SearXNG 2026.11.6 (1.8.7) | [14 November report](../evaluations/news-profile/results/2026-11-14/REPORT.md), [runner](../evaluations/news-profile/run.py) | 20 current-events queries, live against candidate in two alternating rounds; dated, recent and landing-page shares, no gold labels |
| Fetch edge cases and scheduling (1.7.1) | [6 November investigation](../evaluations/fetch-edge-cases/results/2026-11-06/REPORT.md), [reproduction](../evaluations/fetch-edge-cases/README.md) | Connection waits, selector DOMs, response warnings, redirect links, malformed caches and controlled batch timings; no additional hostile-source read demonstrated |
| Public Corpus v2 and retrieval support | [Controlled comparison](../evaluations/corpus-v2/results/2026-11-05/REPORT.md), [reproduction](../evaluations/corpus-v2/README.md) | Deep facts, multilingual/model ablation, standard versus broad retrieval and native package/lifecycle gates; preserves false positives and misses |
| Complete installation and two-device performance | [1.4.0 validation](../evaluations/install-showcase/results/2026-11-04/REPORT.md), [reproduction](../evaluations/install-showcase/README.md) | PyPI-managed workers, native software rendering, retained controlled facts and live outcomes; original failures preserved |
| Expanded ranking and default policy | [400-query experiment](../evaluations/search-policy/results/2026-11-03/REPORT.md) | 299 usable train/100 fresh test, two model judges; modest XGBoost improvement, no demonstrated fresh-read gain; compact supplements retained, learned ranking not deployed |
| Agent source choices | [120-question study](../evaluations/agent-search/results/2026-11-03/REPORT.md) | Frozen 80/40 split, source/RRF menu replay, blinded model judgements, 283 fetched URLs, live pacing/bursts and preserved refusals; supports source order on this host, not general paid-provider superiority |
| Automatic discovery breadth | [Whole-path correction](../evaluations/search-breadth/results/2026-11-02/REPORT.md) | Records the failed public check and the staged MCP → API → TLS/browser recovery before promotion |
| Browser discovery depth | [Broad-search follow-up](../evaluations/broad-search/results/2026-11-02/REPORT.md) | Requested count reaches the worker; bounded same-origin pagination and pooled results; native and live observations |
| Dependency audit and coverage ceilings | [1.1.0 assessment](../evaluations/audit/results/2026-11-02/REPORT.md) | Full dependency locks, vulnerability observations, higher request capacities, compact MCP values and backend identity checks |
| MCP maintenance | [1.0.1 transport checks](../evaluations/mcp-maintenance/2026-11-02/REPORT.md) | SDK upgrade, release identity, strict arguments and access contracts; no source-coverage claim |
| 1.0 release gates | [Evaluation](../evaluations/release/results/2026-11-02/REPORT.md), [method](../evaluations/release/README.md) | Default-stack, fidelity, browser and remote-agent evidence; native CI results and release verification are recorded in the report |
| Native browser navigation recovery | [0.10.1 comparison](../evaluations/drive-recovery/results/2026-11-02/REPORT.md), [method](../evaluations/drive-recovery/README.md) | Reddit listing/thread recovered with native controls; no additional Crunchbase/G2 reads; single-host observations |
| Autonomous read loop and GPU | [0.10.0 comparison](../evaluations/read-loop/results/2026-11-02/REPORT.md), [method](../evaluations/read-loop/README.md) | Five controlled recoveries 0/5 to 5/5; scoped drive handoff; AMD and software pixel checks; no new hostile-source win; Booking assertion coverage lower |
| Mixed content and task evidence | [0.9.2 comparison](../evaluations/content-validity/results/2026-11-01/REPORT.md), [method](../evaluations/content-validity/README.md) | 6/8 labelled long-banner cases surfaced versus 0/8; all 18 fixture facts retained; 32 live observations, no new hostile-source win |
| Current recovery and software graphics | [0.9.0 to 0.9.1](RECOVERY-GAPS.md), [raw bundle](benchmarks/2026-11-01-recovery-next/README.md) | Headed contention 1/6 to 6/6; two JS fixtures 0/2 to 2/2 under defaults; real WebGL pixel test; four hostile sources still unreadable |
| Bot findings and challenge wiring | [0.9 review](REVIEWED-BOT-FINDINGS.md), [raw bundle](benchmarks/2026-11-01-findings/README.md) | Controlled clearance 0/4 to 4/4; strict MCP inputs; no new hostile-source success |
| Workers, corpus and formats | [0.8 measured changes](MEASURED-IMPROVEMENTS.md), [raw bundle](benchmarks/2026-11-01-measured/README.md) | Controlled admission, MSG/XLSB, scanned tables, worker supervision and dual corpus; bounded fixture quality |
| Source/format/browser coverage | [0.6 to 0.7](../evaluations/dependable/results/2026-11-01/REPORT.md), [method](../evaluations/dependable/README.md) | 99/110 to 109/110 mechanical checks; not 110 independent research questions |
| Agent behavior | [Cold-agent method](../evaluations/agent-workflow/README.md), [confirmation](../evaluations/agent-workflow/results/2026-11-01/RESULTS.md), [six-upgrade results](../evaluations/agent-workflow/results/2026-11-01-six-upgrades/RESULTS.md) | Model-, task- and client-specific; includes pilot tuning and failures |
| Installed worker audit | [Audit](../evaluations/worker-audit/2026-11-01/REPORT.md) | Snapshot before later changes; upgrade proposals are not current deployed facts |
| Host performance | [4 October comparison](BENCHMARKS-2026-10-04.md), [raw JSON directory](benchmarks/2026-10-04/) | Historical x86_64/ARM64 comparison, not current latency or coverage guarantees |

The 0.9.1 regression snapshot reports 578 passed, 15 skipped and two network tests
deselected. Public MCP/REST and actual SDK checks are recorded separately. Search
samples returned 10/9/10 results on both tested workers; that is not exhaustive
ranking equivalence. Live tests are observational and subject to upstream changes.

## Limits that remain

- CarGurus, Crunchbase/OpenAI, G2/Notion and Expedia did not become readable in
  the recorded recovery sweep. Persistent Chromium/Chrome profiles did not
  change that outcome. WebGL availability is not an anti-bot bypass score.
- Automatic recovery waits and executes browser JavaScript; it is not a general
  interactive CAPTCHA solver. Browser navigation/response failures remain real.
- OCR, layout and ASR can be wrong. Source pixels, ranges and warnings matter;
  reading a short table is not proof of reconstructing an entire workbook.
- Site traversal sees bounded observed links, not every page. Retention and
  input/page/row/cell limits constrain evidence coverage.
- Public admission leases can temporarily survive adapter crashes/restarts.
  Request retry hints do not imply immediate slot reclamation.
- No general paid-provider quality comparison or defensible aggregate CreepJS
  score has been established by these runs. Default workflows remain keyless.

For a new claim, freeze exact URLs/tasks and expected facts before running, record
version/configuration, distinguish cache hits and acquisition, retain negative
results, and check semantic support separately from term matches. Keep credentials,
login state and full identifying fingerprint data outside publication.

[Documentation home](README.md) · [Agent guide](AGENT-UPGRADES.md) · [API](API.md) · [Evidence](EVIDENCE.md)


## Retrieval reliability candidate

The [2026-11-05 investigation](../evaluations/retrieval-reliability/REPORT.md)
compares discovery readiness/degradation, long-HTML extraction and correlated-DDG
refusals. It retains before/after fixtures and native x86_64/ARM64 measurements;
the dated captures precede the authorized 1.5.2 rollout. They are not new ranking
or universal performance claims.

## Domain-filter evaluation

[HaGeZi filtering controls and resource measurements](../evaluations/adblock/README.md)
retain original failed approaches, local network/evidence controls, native
architecture checks and a small live comparison. They do not claim universal
challenge recovery or zero false positives.

## 1.6.1 retrieval and client-contract evidence

The [1.6.1 candidate investigation](../evaluations/retrieval-review/results/2026-11-06/REPORT.md)
retains the RFC 9110 three-fact comparison, PDF/OCR continuation regressions,
corpus diagnostic cases and performance limitations. The dated reports preserve their original local candidate observations. Final
CI/package/deployment checks are attached to the
[1.6.1 release](https://github.com/halonyx-io/dethrottled/releases/tag/v1.6.1).

The [post-1.6.0 follow-up](../evaluations/post160-review/results/2026-11-06/REPORT.md)
adds unchanged-refresh CPU measurements, real socket transfers during rule
changes, MCP admission framing and crawl/job contract checks. It includes the
cumulative change summary and the gates outstanding at the time of that experiment.

## 1.6.2 concise-response and discovery fixes

The [post-1.6.1 investigation](../evaluations/compact-discovery/results/2026-11-06/REPORT.md)
records paired PDF response serialization, real Chromium sparse-query recovery,
readiness diagnostics and the limits of the live observations. The
[offline harness](../evaluations/compact-discovery/README.md) reproduces the
controlled cases without production state or live-provider traffic. The initial observations alone do not prove hostile-source recovery; the
subsequent DDG experiment below states its live refusal conditions explicitly.

The subsequent [DDG refusal investigation](../evaluations/ddg-recovery/results/2026-11-06/REPORT.md)
records six real 202-to-200 automatic recoveries under an explicitly plain-primary
transport ablation, plus normally configured TLS and browser controls. This proves
the observed request-profile recovery, not universal recovery from an IP-wide ban.
Its [harness](../evaluations/ddg-recovery/README.md) and raw attempts are retained.

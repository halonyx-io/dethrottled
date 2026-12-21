# Shared corpus: coverage, retrieval and operation

Dethrottled **1.5.0** defaults to Corpus v2 (schema 2). It leaves
`corpus.sqlite` intact and writes `corpus-v2.sqlite` beside it.

The corpus searches evidence already acquired. It does not replace live web
search, rerank the default web menu or acquire missing documents. Ordinary
search uses it only when the caller explicitly requests corpus candidates.
Both that path and `/corpus/search` use the same configured retriever.

Corpus v2 names the storage schema. The HTTP routes remain `/corpus/search` and
`/corpus/stats`; there is no `/v2/corpus/stats` route. MCP uses `server_info` with `section="corpus"`.
Dethrottled 1.6.0 advertises both canonical URLs in
`/v2/capabilities` → `corpus.endpoints`.

## Four separate forms of coverage

1. **Harvest:** admit the complete eligible extraction, rather than its first
   4,000 characters or the caller's shorter display excerpt. The default harvest
   limit is eight million characters; oversized admissions are rejected with a
   reason rather than silently prefix-indexed. Upstream extraction limits and
   selected page/row ranges still constrain what was acquired.
2. **Retention:** reuse the existing retained document and namespace whenever
   its URL and complete text match. Direct library insertions without such a
   handle use a public document record. Corpus references do not extend the
   document store's existing expiry/size policy.
3. **Lexical retrieval:** store offset-preserving passages once, with FTS5 over
   the harvested text. Sources exceeding two million lexical characters receive
   distributed windows and an explicit `lexical_budget` omission.
4. **Semantic retrieval:** embed a distributed subset of useful passages,
   initially up to 32 for an ordinary source or 96 above 40,000 characters, for
   each configured model. Normalized duplicate, very short and link-heavy
   passages do not consume that budget. Unembedded text remains searchable
   lexically and reopenable while its retained document exists.

`coverage` includes harvested/retained-at-index/lexical/embedded characters,
lexical and embedded ranges, passage counts, chunker/model versions, source
partial status and omissions. `document_available` reports current handle
availability separately. Offsets refer to the original extracted text;
page markers provide page references. Generic headings provide section context,
but chunks can span adjacent sections. OCR methods and quality warnings are
preserved in provenance; their presence does not establish factual accuracy.

## Retained extraction completeness

New admissions preserve a bounded `provenance.extraction.completeness` summary:
status, assessment, sample/missing counts, selection change and up to eight
extractor names. Strings are capped at 64 characters and counts must be
nonnegative integers no larger than one million. Sample text, anchors and
unrecognized payloads are excluded; metadata is stored once per source.

This describes extraction uncertainty, separately from corpus indexing coverage,
`source_partial` and answer verification. `unverified` never means complete.
Public cross-caller reuse preserves the summary and current document handle.
There is no database schema change or automatic re-fetch/backfill: diagnostics
already discarded by older admissions remain unknown until evidence is admitted
again. The existing versioning policy includes bounded extraction diagnostics;
changed diagnostics can therefore require an ordinary reindex.

## Lifetimes are independent

| Component | Default lifetime |
| --- | --- |
| Search-result cache | Six hours, unchanged |
| Extracted-content/fetch cache | 21 days for articles; 15 minutes for front and section pages, 5 for live blogs, 10 for feeds; one hour for thin, suspect or gated reads |
| Corpus passages and embeddings | **90 days** since their source was last admitted |
| Retained document handles | Existing seven-day expiry and 200 MB shared-store policy |

In 1.6.0, the `lifetimes` object from `/corpus/stats` reports default cache
TTLs, actual retained-document TTL/size policy and configured corpus retention.
Cache age controls can shorten reuse for an individual request. These are four
independent clocks; lookup-only reads do not renew them. Cache writes renew cache entries,
document writes renew retained documents, and eligible corpus admissions renew
the corpus clock. An unchanged admission can renew without re-embedding. A
`fetch` request can write a retained document and re-admit eligible corpus
evidence even when it reused cached extraction. That can renew the document and
corpus clocks without proving a fresh upstream acquisition; inspect acquisition
timestamps separately.

An expired or evicted document handle does not silently delete its still-valid
corpus passages. Retrieval reports the unavailable handle; the stored passage
and offsets remain usable. Corpus coverage counters are indexing snapshots;
`retained_documents.current_chars` reports current full-document availability.

## Diagnosing apparently missing evidence

- A search/extraction cache miss means a new acquisition is needed; it does not
  delete corpus passages. Inspect `retrieved_at`, `cache_age_seconds` and
  `cache_expires_at` on acquisition responses.
- A missing document handle can reflect its seven-day expiry or earlier capacity
  eviction. Inspect `document_expires_at`, hit `document_available`, and
  `index.retained_documents` in corpus stats. The availability boolean does not
  claim which of those causes occurred.
- A passage remains usable until `corpus_expires_at`, subject to corpus capacity
  and explicit deletion/maintenance policies. Expired sources are excluded from
  retrieval before background deletion catches up. Corpus queries do not reset its clock.
- An empty semantic query can also reflect model availability, query/support
  filters or indexing state. Inspect jobs/errors and try relevant lexical anchors;
  absence from one query is not proof that stored data was deleted.

No expiry policy was unified or lengthened to mask these different states.

## Retrieval controls

```sh
curl -G http://127.0.0.1:8787/corpus/search \
  --data-urlencode 'q=ZX-2026-123456' --data-urlencode 'mode=lexical'

curl -G http://127.0.0.1:8787/corpus/search \
  --data-urlencode 'q=compressor valve replacement interval' \
  --data-urlencode 'mode=hybrid' --data-urlencode 'domains=example.org'

curl http://127.0.0.1:8787/corpus/stats
```

`auto` uses lexical matching for opaque identifiers and semantic retrieval
otherwise. `semantic` queries MiniLM and, when enabled, multilingual E5.
`lexical` requires the query terms and verifies opaque identifiers literally.
`hybrid` explicitly combines lexical results and configured semantic models by
reciprocal-rank fusion. It is not the default web ranking policy. Negative terms
such as `-deprecated` exclude matching passages. `domains` is a comma-separated
exact-host/subdomain filter. HTTP/MCP return at most ten results.

384-dimensional vectors, pooling, E5 query/passage prefixes and model-specific
floors are unchanged. Since 1.14.0 the image's E5 weights are int8; their
vectors form a separate index (`e5-<revision>-int8`). When the models change, the
worker re-embeds earlier sources from their retained text in the background,
between new reads, and `/corpus/stats` reports `index.maintenance.model_refresh:
true` until every source is requeued; a source whose retained text has expired
is not re-embedded. The 0.77 floor was rechecked against the corpus evaluations
([report](../evaluations/efficiency/results/2026-12-21-embeddings/REPORT.md)). With no caller override, MiniLM uses 0.22
and E5 0.77. The request `floor` overrides MiniLM; E5 keeps its separately
configured `DETHROTTLED_E5_FLOOR`, as in the v1 dual retriever. One model's
cosine score is never treated as the other's.
These floors alone do not distinguish every unrelated question from a useful
match. Schema 2 therefore defaults to `support=standard`: semantic candidates
need agreement between configured models on the same source, or at least two
non-scaffolding query terms in their title/text (one for a one-term query).
The models may support different passages from that source. MiniLM does not
provide a corroborating vote for predominantly non-Latin-script queries.
Lexical matches remain eligible. This is a retrieval heuristic, not entailment
or answer verification.

When standard retrieval is empty or incomplete, explicitly request
`support=broad`. It preserves all above-floor candidates, including genuine
cross-language matches supported only by E5. Unconfirmed rows carry
`support_status=unconfirmed` and a `retrieval_warning`; inspect their passages
before using them. Standard support trades some semantic recall for fewer
unsupported suggestions. Broad support prioritizes coverage and can return
irrelevant results. Both HTTP and MCP expose this choice, and empty HTTP
responses explain the expansion path. Changing `floor` does not disable support
checks. Schema 1 retains its original behavior and cannot select this policy.

`model_scores`, `fusion_score`, freshness and source provenance accompany hits.
Low scores can correctly yield no results; a hit is not proof that it answers
an arbitrary task. Inspect or reopen evidence before using it.

The MCP `corpus_search` tool exposes `mode`, `domains` and `support`. Explicit
corpus rows in normal search include `corpus_evidence` with coverage, support
checks, warnings and retained-document references. HTTP responses expose
`retrieval_warnings` even when a failed/unavailable model produces no hits.
Use `document` (`action="read"`) / `POST /documents/read` to reopen a public
corpus handle from another agent namespace.

## Indexing and resource bounds

The API commits public admission to a durable queue before acknowledging a read.
Its `corpus_indexing` field reports acceptance or rejection. Tokenization,
embedding and maintenance run in one background thread; no extra Docker service
or new mandatory dependency is introduced. Query inference precedes waiting
background inference between batches. That scheduling is within one API process.

SQLite coordinates workers through a lease. Expired running leases can be
reclaimed after 120 seconds. The old source remains active until a transaction
publishes all prepared passages and configured-model vectors. Superseded jobs
cannot publish. Failed inference retries up to three times with bounded delay;
normal shutdown interrupts do not consume those failure attempts. Job states,
recent errors and per-model counts appear in `/corpus/stats`.

Token admission uses the existing model tokenizers and splits overflowing chunks
without changing tokenizer settings. Unchanged passage/model/revision vectors
are reused. Matrix construction reads bounded blocks, avoiding a full Python
list of decoded vectors. Cached matrices share a 256 MiB budget; oversized
indexes use a bounded streaming scan instead. This budget excludes model weights,
ONNX/tokenizer workspaces, text, Python overhead and SQLite's own caches.

The initial limits are 50,000 embeddings per model and a 512 MiB soft corpus
SQLite target. Pruning removes whole old sources across FTS and both models.
Checkpoints and bounded incremental vacuum run off request paths. The disk
target is soft: WAL, pinned readers and reusable free pages can temporarily
exceed it. Status reports actual database/WAL sizes and target overruns.
Each maintenance transaction removes at most 32 whole sources and 256 entries
from each expired-reference registry. A backlog sets `maintenance.pending` and
the worker resumes it between jobs, rather than waiting for the hourly sweep.
Budgets can be exceeded while that bounded cleanup catches up.
Full-document storage has its separate existing budget.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DETHROTTLED_CORPUS_SCHEMA` | `2` | Default v2; `1` selects the retained v1 implementation |
| `DETHROTTLED_CORPUS_AUTOINDEX` | `1` | Enable automatic admission |
| `DETHROTTLED_CORPUS_RETENTION_DAYS` | `90` | Corpus-only retention |
| `DETHROTTLED_CORPUS_MAX_PASSAGES` | `50000` | Embeddings per model |
| `DETHROTTLED_CORPUS_DB_MIB` | `512` | Soft corpus SQLite target |
| `DETHROTTLED_CORPUS_VECTOR_MIB` | `256` | Shared matrix budget |
| `DETHROTTLED_CORPUS_HARVEST_CHARS` | `8000000` | Whole-source admission bound |
| `DETHROTTLED_CORPUS_LEXICAL_CHARS` | `2000000` | Lexical coverage bound per source |
| `DETHROTTLED_CORPUS_PAGE_PASSAGES` | `32` | Ordinary source semantic budget |
| `DETHROTTLED_CORPUS_LONG_PASSAGES` | `96` | Long source semantic budget |
| `DETHROTTLED_CORPUS_QUEUE` | `256` | Pending/running source limit |

Compose passes these settings through. Installing the package starts no worker
and downloads no weights. A base Python install can build/query FTS without
semantic dependencies/weights; coverage explicitly records unavailable semantic
indexing. Install existing model assets and reindex retained sources to enable it.

## Public evidence and isolation

Automatic admission requires an explicit public, stateless acquisition. Local
fetches with `public_only=false`, private/authenticated content, cookie-backed
interactive reads and credential-bearing URLs are not automatically shared.
`public_only=true` alone is network protection, not a general proof that content
is public. The server also checks acquisition provenance. Explicit library
admission is an operator assertion of public visibility.

The public-document registry permits cross-agent reads of registered public
handles without making their original namespace readable. It never searches
arbitrary other private namespaces. Caller identity and credential fields are
not stored as source provenance.

## Migration, repair and rollback

Migration is local-only and bounded. It reads retained documents, never re-fetches
URLs, skips obsolete versions, records expired/partial/unknown/private outcomes,
and tracks stable document IDs across restarts and SQLite rowid reuse. Run each
batch again until its `scanned` count is zero:

```sh
docker compose exec dethrottled python -m dethrottled.corpus_migrate --limit 32 --drain
```

Legacy v1 passages contain neither full-source text nor reliable visibility
provenance. They cannot reconstruct discarded sections, and are not silently
made public. Missing/expired retained bodies require a new acquisition. The
explicit `--trust-legacy-public` option asserts that the selected legacy retained
documents are public; use it only after reviewing that assumption. Reset progress
with `--reset-cursor` when deliberately revisiting previously skipped records.
Do not use that option to bypass known private/authenticated flags.

After adding model assets, or when repairing failed jobs:

```sh
docker compose exec dethrottled python -m dethrottled.corpus_migrate --reindex --limit 32 --drain
docker compose exec dethrottled python -m dethrottled.corpus_migrate --retry-failed --limit 32 --drain
```

These commands operate on available retained text and preserve the current
active index until replacement is ready. `--reindex` and `--retry-failed` resume separate, bounded repair cursors. Repeat
batches until no sources are requeued and no work remains pending/running; use
`--reset-cursor` to begin another repair campaign. In-flight jobs are preserved.
`--drain` processes currently claimable work; another active worker or retry
delay can leave work for the API worker, as the returned status shows. Failed jobs whose full document has expired need re-acquisition.

To roll back, set `DETHROTTLED_CORPUS_SCHEMA=1` and recreate the API container.
The v1 SQLite file was not migrated in place or deleted. V2 admissions made
since the switch are not automatically copied back to v1. Keep both files and
an ordinary SQLite backup until validation is complete. Unreviewed v1 history
predates the new visibility policy; restrict it to trusted callers.

[Dated validation report](../evaluations/corpus-v2/results/2026-11-05/REPORT.md) ·
[Reproducible harnesses](../evaluations/corpus-v2/README.md)

[Documentation home](README.md) · [API](API.md) · [Configuration](CONFIGURATION.md)


### Updating from 1.5.0

Version 1.5.2 keeps document IDs and namespaces together when identical public
content is fetched by another caller. It also repairs existing source references
from the verified public-document registry on first startup. This corrects retained
document availability and prevents later reindex jobs from using a stale namespace;
it does not change passage ranking, model floors or public eligibility.

## Candidates are not answer coverage

`/corpus/search` labels its result kind as `retrieval_candidates`. `count` counts
returned passages, not supported facts. `per_url` counts one page once
whatever address it was indexed under, and a passage whose text matches one
already returned from another page (a mirror) is listed under that hit's
`duplicates` instead of being returned again. Nothing is removed from storage. `support_status=model_agreement` means
retrievers selected the same source; it is not corroboration by independent
sources and does not establish that an answer is present. Both standard and broad
support retain `answer_support=unverified`.

Schema-2 hits include bounded `query_anchors`: matched/unmatched meaningful query
term counts and up to twelve terms in each list (64 characters per term), scoped
to the returned passage and title. This is literal overlap, not entailment or a
whole-corpus coverage check. A missing term can reflect an absent fact or a useful
paraphrase. These diagnostics do not change filtering, model floors or ordering.
Inspect the actual passage before asserting coverage; lexical queries can help
locate exact names/identifiers but cannot establish the absence of paraphrases.

Capabilities retain `corpus.endpoints` and add `corpus.requests` with HTTP methods,
required query parameters and an executable example. REST uses
`GET /corpus/search?q=...`; MCP uses `corpus_search(query=...)`. Stats use
`GET /corpus/stats` without a required query parameter.

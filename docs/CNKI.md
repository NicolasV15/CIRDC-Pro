# CNKI theses metadata maintenance

[English](CNKI.md) | [简体中文](CNKI_CN.md) | [Project Overview](../README.md)

The independent `siftra.cnki` package manages doctoral (`CDFD`), master's
(`CMFD`) and unspecified (`CDMD`) metadata. `CJFD` and `CPFD` database codes
are reserved and accepted without assuming a thesis degree. MySQL and local
SQLite FTS5 use the same normalization, alias and abstract quality engine.
IEEE, arXiv and website sources are outside this engine's write boundary.

## Access and source boundary

CNKI public search endpoints may require CAPTCHA or return access restrictions.
This engine never bypasses CAPTCHA or anti-automation controls. `probe` is an
explicit network check; all ingestion commands below read supplied exports.
There is no automatic source crawling or invented metadata.

Supported exports: RefWorks text, EndNote, NoteFirst XML, RIS, CSV/TSV and
JSONL. XML parsing disables external entities and network access. RefWorks
supports adjacent author tags, `A3` advisors, degree labels in `CL`, `IS`
issue codes, DOI links and the approximately 1000-character abstract cutoff.
Use neutral asset kinds `fulltext_bundle`, `caj_archive` or `page_archive`
when exchanging full-text extraction results with other components.

## Private configuration

Keep the profile outside Git. Set `raw_root`, `state_dir`, `index_path` and a
stable `database_id`; local state and SQLite must reside on local storage.
For MySQL use a dedicated database and pinned identity, then run `db-check`
and `doctor` before use. Schema version 1 is finalized for new independent
CNKI databases; an incompatible existing database is rejected, never adopted
or migrated silently. Development environments stay separate from live workers.

```sh
python -m siftra.cnki.provision --config private/cnki-owner.json \
  --database dedicated_cnki --output private/cnki-provision.sql
sh tools/cnki --config private/cnki.json initialize
sh tools/cnki --config private/cnki.json db-check
sh tools/cnki --config private/cnki.json doctor
```

## Shard planning and source coverage

A shard ID is `{db_code}/{scope_type}/{scope_key}/{year}`. Scope types are
`CLC`, `UNIT`, `TOPIC` and `ADHOC`. Scope keys are ASCII letters, digits,
dots, underscores or hyphens, 1–64 characters; directory traversal is rejected.
Years are 1978–2100; missing years use `0000`.

```sh
sh tools/cnki --config private/cnki.json shard-plan \
  --db-code CDFD --scope-type CLC --scope-key TN4 --year 2026 --expected-total 1240
sh tools/cnki --config private/cnki.json stage-batch exports/batch_1_500.txt \
  --shard CDFD/CLC/TN4/2026 --items 1-500 --expected-total 1240
sh tools/cnki --config private/cnki.json shard-status CDFD/CLC/TN4/2026
sh tools/cnki --config private/cnki.json shard-status
```

`catalogInfo/shards.json` registers plans. Snapshots are stored at
`articleInfo/{db_code}/{scope_type}/{scope_key}/{year}.json`. Each contains
`schema_version`, `shard`, `coverage` and normalized `records`. `coverage`
records declared item/page ranges, actual covered item intervals, source counts,
evidence checksums and exact `missing_item_ranges` / `missing_page_ranges`.
Page and item intervals are inclusive; a page remains missing while any of its
expected items is missing. Database `paper_files.ordinal` is zero-based.

Batches accept at most 500 items, with a default page size of 50. A short
non-final batch fails with `batch_count_mismatch`. Explicit
`--allow-short-batch --short-reason 'source explanation'` preserves the reason;
only parsed positions count as covered. A short final batch also retains its
missing tail. Empty or overlong packages are rejected. Replaying the same
source/range does not duplicate its batch ledger or papers. Conflicting totals
and page sizes require explicit replanning before ingestion; populated shard
plans cannot have their totals silently changed.

Coverage states are `pending` (unprobed and empty), `partial`, `complete`,
`source_no_data` (confirmed zero) and `split` (over 6000).
Closure requires all expected intervals and at least
one unique paper. A `split` parent refuses ingestion. Register child plans
using a finer CLC key or an issue-specific safe key and query description,
with `--parent PARENT_SHARD_ID`; each leaf must contain at most 6000 items.
Child counts are source observations, never guessed by the engine.

Original bytes are retained under
`metadata/.evidence/batches/{db_code}/{scope_type}__{scope_key}__{year}/`.
Every registry and snapshot write stages bytes, verifies SHA-256, keeps the
previous version in sibling `.backups/`, then uses `os.replace` and a directory
flush. A dataset writer lock serializes internal commands. Read-only status does
not initialize a database or resume work. An interrupted registry update is
reconciled from the authoritative shard snapshots on the next sync.

### IC core preset and routed exports

```sh
sh tools/cnki --config private/cnki.json seed-shards --preset ic-core --sync
sh tools/cnki --config private/cnki.json ingest-export exports/CDFD_TN43_2025_0001-0002_of_0005.jsonl
sh tools/cnki --config private/cnki.json ingest-export exports/CNKI-drop.xml --local
```

`ic-core` seeds 552 shards across 23 CLC keys (7 under TN4, 6 under TN3 and
10 under TN7), doctoral and master's databases, and the years 2015–2026.
Unprobed plans have `expected_total: null`. Reseeding preserves observed totals,
records and covered intervals. `--sync` publishes plans to database manifests.
Use the same `--page-size` (default 50) when reseeding existing plans.

`ingest-export` routes a numbered filename of the form
`DB_[SCOPE_TYPE_]SCOPE_KEY_YEAR_START-END_of_TOTAL.ext` as a precise batch.
Omit the scope type for CLC. The numbered range and total drive item and page
coverage, with the same validation and short-batch options as `stage-batch`.

For other filenames, routing uses each record's database and degree year.
An IC core CLC prefix takes priority (for example, `TN432` routes to
`TN43`), followed by a general CLC code, a usable unit code, or
`ADHOC/default`. The engine retains original bytes and record-level evidence
references. CLC and UNIT drops leave source totals and page coverage intact.
UNIT keys longer than 32 characters remain in the canonical document and
SQLite mirror. The MySQL indexed unit column is empty for those records.
ADHOC coverage describes the imported set. Ingest runs incremental sync after
routing. Use `--local` for SQLite. MySQL accepts `--no-index` and
`--no-export` to defer publication.

## Four-level identity and abstract quality

Lookup uses lowercased `kns_filename`, normalized DOI/DOI slug, `cnki_id`,
and a deterministic fingerprint of title, author, institution, year and degree.
The KNS filename is separate from the DOI suffix; `unit_code` is extracted
from `d.cnki.{unit_code}.{year}.{sequence}`. New primary IDs prefer KNS,
then the DOI slug, then `CNKI:` plus the first 20 fingerprint characters.
Existing primary IDs and integer paper IDs remain stable when stronger keys
arrive. Every discovered primary-ID spelling is registered as an alias.
Unknown `CDMD` records can gain a known degree and database code in place.
Conflicting strong identifiers cannot merge just because fingerprints match;
an alias bridge between two existing papers fails explicitly.

Abstract states are `pending` for empty text, `preview` for explicit truncation
markers or ellipsis endings at 300 or more non-whitespace characters, and
`complete` otherwise. Short complete abstracts retain their quality.
`complete` is protected against both `preview` and `pending` in shard merges
and database upserts, regardless of relative text lengths. Stage 4 can explicitly
attest completeness and replace an old preview with a shorter complete abstract.

## Incremental sync and legacy imports

```sh
sh tools/cnki --config private/cnki.json sync-local
sh tools/cnki --config private/cnki.json sync
sh tools/cnki --config private/cnki.json import-local exports/
sh tools/cnki --config private/cnki.json import exports/
```

`sync-local` needs no MySQL. Both modes maintain `paper_aliases`,
`manifests(path, sha256, digest, ...)` and `paper_files(path, paper_id, ordinal)`.
`sha256` and compatibility field `digest` contain the same checksum.
Unchanged snapshots skip ingestion. SQLite also exposes `shard_manifests` and
Chinese/English FTS5; MySQL indexing mirrors the alias and membership ledgers.
The current whole-dataset export is `metadata/papers.jsonl` with its checksum
in `metadata/manifest.json`.

Legacy imports first archive to `articleInfo/{db_code}/ADHOC/default/{year}.json`
then invoke the same sync engine. ADHOC closure describes the imported set,
not a claim of exhaustive source search. Missing years use `0000`. Invalid
records fail explicitly instead of being reported as a successful empty import.
Old `--no-index` and `--no-export` options on MySQL imports remain available.

## Stage 4 enrichment and recovery

```sh
sh tools/cnki --config private/cnki.json enrich-local enrich_patch.json
sh tools/cnki --config private/cnki.json enrich enrich_patch.json
```

A patch is one object, an array, or `{"patches": [...]}`. Identify an existing
paper by integer `paper_id` or an accepted `cnki_id` alias. Supply metadata
fields directly or inside `fields`, for example:

```json
{
  "cnki_id": "CDFD:d.cnki.ghnsu.2026.000131",
  "source": "fulltext_extract",
  "fields": {
    "abstract": "完整中文摘要。",
    "abstract_state": "complete",
    "abstract_en": "Complete English abstract.",
    "title_en": "Dissertation title",
    "major": "集成电路科学与工程",
    "clc_codes": ["TN432"]
  }
}
```

Declared metadata fields and `references` / `reference_metadata` are accepted.
Unknown patch fields are rejected rather than silently discarded. All targets are validated before a patch batch is
committed. Original patches are retained in `metadata/.evidence/enrich/`.

After commit, `paper_files` locates every owning snapshot. The engine verifies
each ordinal's identity, atomically rewrites its canonical metadata, refreshes
all manifest checksums, then clears `shard_dirty`. FTS5 and the JSONL export
are refreshed. An I/O failure fails the command and leaves committed dirty rows
for the next `sync` or `sync-local`. Recovery preserves committed enrichment
while ingesting newly staged records, then repairs every owning snapshot.
An enrichment target with unsynchronized source changes fails before commit
with `enrich_requires_sync`; run sync first and retry the patch.
Database and filesystem publication are recoverable steps, not one distributed
transaction. Golden shard snapshots alone can rebuild enriched metadata.

## Integrated shard baseline

The shard, alias, abstract-state, incremental-sync and reverse-writeback engine
is implemented within the metadata package. Verification covers local preview,
CLI dispatch, isolated SQL initialization and identity checks, coverage gaps,
identity conflicts, failed atomic replacement,
interrupted enrichment recovery and golden-snapshot rebuild. WO-1 was accepted
at `823b22d6` and fast-forwarded into the integration branch. No service
deployment or source collection is part of these work orders.


## Independent reference history

MySQL adds only `cnki_reference_state`, `cnki_reference_snapshots` and
`cnki_references`; core paper columns stay unchanged. SQLite contains the same
three canonical tables, plus read-only compatibility views `reference_state`,
`reference_snapshots` and `reference_items`. The initial MySQL contract is still
version 1 for new independent databases. Older incomplete contracts are rejected
by `db-check`; this work does not migrate or alter existing live databases.

Each accepted observation has a SHA-derived 32-character version and an immutable
`referenceInfo/{db_code}/{safe_cnki_key}/{version}.json` file. Snapshot rows retain
the relative path, exact SHA-256, count and timestamp. Publication flushes staged
bytes, then creates the destination atomically without replacing a prior version.
Replaying identical content reuses its version and original file; changed source
content or changed link results produce a new version. File integrity is checked
on reads. An interrupted insert may leave an orphan file; retry verifies and reuses
that exact file. Historical versions remain available after later observations.

States are `missing`, `queued`, `fetching`, `complete`, `no_data`, `unavailable`,
`partial`, `blocked`, `failed` and `disabled`. A failed or blocked observation
retains the previous version and count. The read result exposes its current state
alongside `snapshot_state`, so cached successful references do not masquerade as
a successful new source check. Missing state has `expected_total: null`.

Nonempty references default to complete only when their numbering is contiguous
and no declared total is missing. Gaps or short declared totals are partial;
forcing complete with missing entries fails. Empty references need explicit proof:
`expected_total: 0` plus either `source_presence: absent` / `empty_reason:
section_absent`, or `source_presence: present` / `empty_reason: zero_count`.
An unexplained empty array is rejected, never converted into no_data.

## Four-way reference links

Optional foreign index paths belong in the private profile:

```json
{
  "reference_indexes": {
    "ieee": "/path/to/private/search.sqlite",
    "arxiv": "/path/to/private/arxiv/index.sqlite"
  }
}
```

An optional `cnki` path overrides the default local `index_path`. Every lookup
uses a separate SQLite `?mode=ro` connection with `query_only=ON`. The CNKI
index must match the private profile's pinned database identity when provided. Missing
unconfigured foreign indexes simply cannot produce links; a configured missing
or incompatible index fails explicitly. No foreign table, schema or source file
is changed. IEEE `docs`, CNKI `documents` / aliases and both arXiv document and
FTS metadata layouts are supported. DOI matching uses available DOI columns or
the document's DOI; an index without DOI data can still match its arXiv IDs.

Matching order is exact DOI, exact arXiv ID, exact CNKI filename, then a unique
long title with year difference at most one and matching first-author surname.
DOI ties across libraries prefer IEEE, CNKI, then arXiv. Duplicates within a
library are ambiguous. Title matches must be unique across all configured
libraries. Title thresholds are 24 Latin/digit characters or 10 Han characters
after normalization; short titles, missing authors, wrong years and ambiguities
cannot force a link. Deleted indexed targets are excluded.

Generated targets are `ieee_paper` at `/papers/{number}`, `arxiv_paper` at
`/arxiv/papers/{internal_id}`, `cnki_paper` at `/cnki/papers/{internal_id}`, or
`scholar` at `https://scholar.google.com/scholar?q=...`. Internal identifiers are
validated numbers; external queries are encoded from DOI, title or citation text.
Supplied target URLs are ignored. No network request is needed to build links.
The target index on `(target_kind, target_id, paper_id)` supports reverse lookup
of citing CNKI papers; join the state table's current version to avoid counting
historical versions twice.

## Enrichment and reference commands

```json
{
  "paper_id": 1,
  "fields": {
    "abstract": "完整摘要。",
    "abstract_state": "complete",
    "references": [
      {"order": 1, "label": "[1]", "text": "An example citation", "doi": "10.9999/example"}
    ],
    "reference_metadata": {
      "source": "fulltext_extract",
      "state": "complete",
      "expected_total": 1
    }
  }
}
```

Reference items accept `order`, `label`, `text`, `title`, `authors`, `year`,
`doi`, `arxiv_id` and `cnki_key` / `kns_filename`; plain citation strings are
also accepted. Orders are positive, unique and one-based. Metadata sources are
`fulltext_extract`, `c8_appinfo`, `cnki_export` or `manual`. `reference_metadata`
accepts `state`, `source`, `expected_total`, `source_presence`, `empty_reason`,
`error` and optional explicit `version`. Errors are short sanitized codes.
A state such as blocked can be reported with metadata alone and no items.

Both `enrich` and `enrich-local` validate reference input before committing
metadata. After metadata commit, shard writeback and index refresh, reference
observations publish their own snapshots and calculate links against committed
indexes. A later reference I/O failure fails the command, retains its old
reference version and leaves already committed metadata intact. Retry the same
patch to finish; these steps are recoverable rather than one distributed
transaction. A declared partial or blocked reference result makes enrichment's
result partial. Supplying no reference fields leaves existing reference history
unchanged.

```sh
sh tools/cnki --config private/cnki.json references status 1
sh tools/cnki --config private/cnki.json references read 1 --offset 0 --limit 50
sh tools/cnki --config private/cnki.json references read 1 --order 2
sh tools/cnki --config private/cnki.json references read 1 --version VERSION
sh tools/cnki --config private/cnki.json link-references --paper-id 1
sh tools/cnki --config private/cnki.json link-references
```

Read/status never initialize or migrate the local index. The private profile's
`mode: local_preview` or absence of MySQL selects local reads and writes;
`link-references --local` can explicitly select local writing. Read results use
`number`, `state`, `version`, `total`, `expected_total`, `offset`, `limit`,
`next_offset` and `items`; `--order` returns one `item`. `--version` selects a
historical snapshot. Relinking creates a new version only if deterministic link
results changed and preserves any outstanding source failure state. MySQL
publishes changed papers' reference history into its own SQLite reader mirror.

## Advisor expansion and work-order state

`paper_advisors(paper_id, advisor_name, advisor_order, institution, unit_code,
major, degree, degree_year)` expands only canonical thesis metadata. Advisor order
is one-based. Updates replace that paper's expanded rows; deleted papers disappear
from the expansion. Existing local indexes backfill the table when upgraded.
Composite indexes cover institution/advisor/year, advisor/institution/year and
unit/advisor/year. Group by `(institution, advisor_name)` so same-named advisors
at different universities remain separate. No profile crawling or inferred
cross-institution identity is involved. Keyword evolution can join canonical
`documents` by `paper_id`.

WO-2 implements reference history, read-only links, advisor expansion and CLI
integration. Acceptance covers SQLite and an isolated socket-only SQL server,
immutable replay and version history, safe links, count/state validation,
failed-write recovery, source-index isolation and enrichment through reader
mirrors. It remains on its work-order branch for integration review.

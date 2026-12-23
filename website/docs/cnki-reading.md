# CNKI local thesis reading bundles

[English](cnki-reading.md) | [简体中文](cnki-reading_CN.md) | [Website Guide](../README.md)

WO-3 provides an explicit, local ingestion command in the website package. It
reads an already authorised file and produces a reading bundle and a flat
Stage-4 enrichment patch. It does not acquire papers, write catalog databases,
change services, or run from website GET requests. WO-1/WO-2 consume the patch;
WO-4 owns the read-only resource routes. Ordinary reading never starts conversion.

## Stage 2B integration (WO-7)

The production-baseline integration preserves website version `0.3.2.post3` and
its steady-state indexer fixes. Configuring `SIFTRA_CNKI_READER_CONFIG` adds CNKI
to the existing unified homepage; without it, IEEE/arXiv defaults remain intact.
Both `sources=cnki` and the legacy `source=cnki` select thesis filters and the
university/advisor disclosure. Thesis details preserve the opening unified query
and list restoration, reading bundles, four-way reference targets and original
file links. Signed-in favorites use the verified CNKI identity with version zero;
no account schema migration is required.

Research Skill `1.4.0` adds optional read-only thesis search, metadata, references,
advisor lineage, resource status and version-pinned cached content. See the
maintained Skill's `references/cnki.md`. No CNKI tool requests acquisition or
conversion. Unit and browser acceptance use isolated fixtures and synthetic
reading bundles; real 80–200 page CAJ/NH conversion calibration remains WO-8.

## Setup and private configuration

Use the website development environment, separately from the root maintenance
package. Install the website package with its development dependencies and
`PyMuPDF>=1.24,<2` in that environment. PyMuPDF is an explicit prerequisite of
this optional ingestion module; it is not added to the maintenance package.

Install the MIT-licensed [caj2pdf-rust v0.8.1](https://github.com/rwv/caj2pdf-rust/releases/tag/v0.8.1)
outside source control. Independently verify the executable's SHA-256 and put it
in a private JSON profile. Install system Noto CJK and DejaVu Sans fonts. On
Debian-family systems these are supplied by `fonts-noto-cjk` and
`fonts-dejavu-core`. Do not vendor tools, fonts or actual theses into Git.

The profile is selected by `--config "$BUNDLE_PROFILE"` or the environment
variable `SIFTRA_CNKI_BUNDLE_CONFIG`. Example keys, with placeholder values:

```json
{
  "raw_root": "private-data/cnki",
  "catalog_path": "private-data/catalog.json",
  "caj2pdf_bin": "private-tools/caj2pdf",
  "caj2pdf_sha256": "REPLACE_WITH_VERIFIED_64_HEX_DIGEST",
  "font_dirs": ["private-fonts"],
  "mineru": {
    "endpoint": "https://mineru.example",
    "api_key": "REPLACE_WITH_PRIVATE_TOKEN",
    "poll_budget": 900,
    "max_pages": 400
  }
}
```

Paths are resolved on the invoking computer, relative to its working directory
when relative. Omit `font_dirs` to check standard system font directories. Omit
`mineru` for PDF-only operation; omit the tool configuration for direct PDF/KDH
ingestion. Checksum validation is optional; when configured it is mandatory on
every tool invocation. Keep actual paths, endpoints and credentials private.

```sh
python -m siftra.web.cnki_bundle --config "$BUNDLE_PROFILE" doctor
python -m siftra.web.cnki_bundle --config "$BUNDLE_PROFILE" ingest-file "$SOURCE_FILE"
python -m siftra.web.cnki_bundle ingest-file "$SOURCE_FILE" \
  --raw-root "$RAW_ROOT" --cnki-id 'CDFD:synthetic-example.nh' --no-mineru
python -m siftra.web.cnki_bundle --config "$BUNDLE_PROFILE" ingest-file "$SOURCE_FILE" \
  --mineru-output "$MINERU_OUTPUT"
```

`doctor` returns separate checks for PyMuPDF, POSIX memory limits, the exact tool
version, Noto CJK and DejaVu Sans. A full doctor failure exits nonzero;
`pdf_direct_ready` separately reports whether direct PDF ingestion is possible.
Missing tool/font prerequisites do not disable the direct PDF/KDH path.

## Identity and matching

A catalog can be a JSON array or a shard/export with `records` (also `papers`).
Each record must include `cnki_id`; `paper_id` is the website's positive internal
ID when available. Match uniquely by `--cnki-id`, `--filename`, `--doi` or
`--title`. Without an explicit selector, match the source basename/FileName,
the DOI's `d.cnki.*` component, or `标题_作者` basename. Ambiguous matches fail;
the command never chooses the first of several matches.

Alternatively use `--index-path "$CNKI_INDEX" --database-id "$DATABASE_ID"`
(or `index_path` and `database_id` in the profile). The existing local-preview
`documents(id, document, deleted)` index opens with `mode=ro`, `query_only`, an
8-second query budget and pinned `identity.database_id` validation. No MySQL
connection is made. A direct `--cnki-id` without a catalog is an explicit manual
identity assignment; supplying `--paper-id` binds resource URLs to the website.
Identity matching establishes a catalog association, not proof of file contents.

## Binary formats and conversion

| Probe result | Handling |
| --- | --- |
| PDF, including a PDF header within the first 1024 bytes | Strip only the prefix, validate pages, preserve existing outlines and PDF bytes. |
| `CAJ\0` | Read count at `0x110`, then 308-byte GB18030 outline records at `0x114`; rebuild PDF with the pinned tool. Zero-length page-table rows are allowed. |
| HN-A (`HN\0\0` + `90010000`) | Read count at `0x158`, records at `0x15C`; convert scanned pages. Never use legacy COMPRESSTEXT as thesis text. |
| C8 | Decode every page's supported native glyph records and trailing APPINFOSIGN XML. |
| HN-B (`HN\0\0` + `c8000000`) | Handle 12/20-byte page indexes and native modes 0/2. |
| KDH 2.00 | XOR from `0xFE` with `FZHMEI`, validate the recovered PDF and its outlines. |
| TEB / TTKN | Return `unsupported_drm` with signature bytes and offset, before any converter invocation. |
| CAA `[TARGET]` | Return `descriptor_only`; never follow its target. |

Truncated headers, invalid offsets/TOC hierarchy, decompression bombs, invalid
XML and unknown variants fail explicitly. XML entities/network loading are
disabled. Native glyph evidence is not an assurance of general font fidelity:
unmapped glyphs or unknown controls mark a page `partial`, and that page cannot
replace complete metadata. HN-A and unverified compressed text layers are
excluded even when their bytes resemble readable prose.

Configured tools are checked with `inspect INPUT --json --bookmarks` against the
Python probe: format, physical page count and CAJ/HN-A outlines must agree.
Conversion uses the v0.8.1 syntax `caj2pdf INPUT --no-bundled-fonts -o OUTPUT`.
Every invocation has a separate temporary working area, closed stdin, a cleaned
environment, no shell and a 2 GiB POSIX `RLIMIT_AS` ceiling. Version, inspection
and conversion share one 180-second per-paper deadline.
The output stages as `.part.pdf` on the destination filesystem. Signature, usable
page count and native-outline page bounds are checked before `os.replace`.
Nonzero exits, partial conversions and timeouts do not replace prior good data.

## Bundle layout and publication

```text
papers/{db_code}/{safe_item_key}/
  manifest.json
  original/
    source.{pdf|caj|nh|kdh}
    source_probe.json
    paper.pdf
  derived/{render_id}/
    document.json
    content.html
    assets/fig_0001.png
    enrich_patch.json
```

Unsafe item keys become a stable `item-` SHA-256 key. Bundle paths and imported
assets are confined to their configured roots; symlinks and archive traversal
are rejected. A per-paper file lock serializes explicit ingestion. Original
bytes and their SHA-256 remain immutable; a different source for the same key
fails rather than silently replacing evidence. An initial bundle is renamed
into place only after all its files are ready. Existing bundles retain earlier
renderings; their manifest switches last. Failure preserves the previous manifest.

`render_id = sha256(paper_pdf_sha256 + converter_version)[:32]`.
Here the rendering converter version includes the binary/direct-converter
version, bundle renderer/PyMuPDF versions and the imported parser-input digest
(including assets), so a new parser output gets a new immutable version. Each manifest
records per-render file hashes, verified when a rendering is reused.

`document.json` provides `version`, `source`, `toc`, `assets_total`,
`assets_ready`, `fetched_at`, asset descriptors and extraction status. Sources
are `cnki_caj_parse` or `pdf_parse`. When `paper_id` is known, generated body/asset
URLs use the WO-4 `/api/cnki/papers/ID` contract with `?version=HASH`. Otherwise
assets use bundle-relative paths and `data-asset-id`; the provider binds URLs
before serving. There is no HTTP provider added by this work order.

## MinerU and outline alignment

The client follows the [MinerU 4.1 Tasks API](https://github.com/opendatalab/MinerU/blob/master/docs/en/usage/tasks.md):
one JSON creation, one raw PUT when requested, bounded polling and a per-file
result ZIP. It requests `default` output and validates a `4.1.*` worker version.
The local page cap is 400, the default total polling/transfer budget 900 seconds.
It never submits an unknown `max_pages` field to the upstream API or silently
truncates a longer thesis. It does not retry task creation or successful uploads.
API authentication is confined to the API origin; redirects are rejected.
Explicit private `allowed_origins` entries permit a separate object-storage
upload/download origin without forwarding the API token.

Directory imports support current `structured_content.json`, legacy
`*content_list.json`, or one Markdown file with local raster images. Multiple
candidate documents, partial structured documents and missing assets fail.
Legacy `bbox` coordinates use the normalized 0..1000 convention; explicit
`bbox_space="pdf_points"` accepts PDF points. Page indexes start at zero.
Figures/tables with geometry are cropped from the PDF at 300 DPI; imported
raster files are signature checked and re-encoded as PNG. SVG and external
images never enter the asset pack. Parser HTML is not a trusted input: prose is
escaped, tables use a restrictive server-side allowlist, and formulas/citations
use generated `doc-math[data-copy-tex]` and `data-citation-order` markup.

Native outlines define the TOC skeleton and levels. Headings match within one
physical page and by title similarity; unmatched outline entries receive stable
anchors at their page boundary. Spurious OCR headings do not become TOC entries.
Markdown without page mapping can use a unique, nearly exact title match,
explicitly marked `title_only`; it cannot claim page calibration.

Without MinerU the manifest reports `resources.pdf.state="ready"` and
`reading_state="not_configured"`. The PDF keeps native outlines; the required
derived files still include a patch and a `document.json` describing the missing
HTML preparation. Scans without usable text report `extraction.state="missing_text"`;
no abstract is invented and no unavailable OCR is labelled complete. A configured
parser failure fails ingestion explicitly; it does not masquerade as PDF-only success.

## Enrichment contract and validation

`extract_thesis_enrich_patch` accepts physical PDF/OCR pages, optional native
complete glyph pages, the native TOC and optional APPINFOSIGN references. It
returns a flat object with `cnki_id`, optional `paper_id`, `enriched_sources` and
only fields actually extracted: `abstract`, `abstract_state="complete"`,
`abstract_en`, `title_en`, `major`, `clc_codes`, `keywords`, `keywords_en`,
`references`. It never emits empty placeholder fields to erase catalog values.

Both abstract heading and keyword terminator must be present, without preview
ellipsis, PUA or replacement glyphs. Complete abstracts are not length-capped.
Front matter ends before the first chapter when the TOC locates it. Reference
slicing prioritizes the native reference chapter and the next same/higher-level
chapter, including boundaries sharing a page. Without a TOC it searches only the
last quarter for a reference heading. Entries preserve complete wrapped text and
contain `order`, `label`, `text`, with `title`, `authors`, `doi`, `arxiv_id`, `year`
when found. APPINFOSIGN NoteItems are a fallback source. Missing evidence remains
missing; a parsed list does not establish source completeness or correct cross-library links.

The output patch can be passed to the WO-1/WO-2 `enrich` or `enrich-local`
command in the separate maintenance environment. This module does not invoke it.
Synthetic fixtures cover all variants, refusal/malformed cases, restricted tool
invocation, atomic failure behavior, native TOC/HTML alignment, raster crops,
Tasks/ZIP boundaries and complete bilingual metadata/reference extraction:

```sh
PYTHONPATH=website/src python -m pytest website/tests/test_cnki_bundle.py
```

Real thesis visual fidelity, a real pinned executable and a live MinerU endpoint
require the later WO-6 acceptance; synthetic conversion/HTTP mocks are not that
evidence. This work order stops at its isolated branch for integration review.

WO-3 handoff: the implementation starts at WO-0 baseline `794617ee` and its
90 synthetic acceptance cases pass in a separate website development environment.
The additional website regression run found two theme-asset 404 tests; both also
fail against that unchanged baseline without frontend build artifacts. No frontend
files were changed. The WO-3 branch itself performs no merge or deployment. Its read-only
consumer is described in the WO-4 section below; real-file acceptance remains
WO-6 work.

## WO-4 read-only website interfaces

The integrated WO-2/WO-3 baseline is `452bd8ff` (integration previously
`823b22d6`). The website now consumes their published catalog/index and bundle
formats. Set `SIFTRA_CNKI_READER_CONFIG` to a private reader JSON profile; without
it no CNKI routes are mounted. Add `raw_root` to that profile to enable local
reading bundles. This is the same raw root used by the explicit ingestion CLI,
not a directory created or repaired by the website.

A local-preview profile contains `mode: "local_preview"`, `index_path` and the
verified `database_id`. A MySQL reader profile also supplies `mysql` with a
SELECT-only account. These profiles are separate from the browser and stay
outside source control. MySQL detail, alias and reference queries explicitly
start `SET TRANSACTION READ ONLY`, use an eight-second statement/connection/read
budget and validate application, instance UUID and schema identity. The
transaction closes with rollback. Search, overview and advisor aggregation in
both modes use the published SQLite FTS5 and `paper_advisors` index: WO-2
materializes advisor rows there, not in a MySQL advisor table. SQLite connections
use `mode=ro`, `query_only`, a read transaction and an eight-second progress
budget. Missing/incompatible indexes fail; no GET initializes a database.

All routes below are relative to `/api/cnki` and support read-only access:

| GET route | Contract |
| --- | --- |
| `papers` | Existing bilingual query/FTS/cursor semantics, plus exact `advisor` and `has_fulltext=1` (ready) or `0` (not ready). Cursor identity includes both filters. Items include `abstract_state`, `has_document`, `has_fulltext`, `unit_code`, `issue_code`, `enriched_sources` and a resource summary. |
| `overview` | Metadata counts plus `fulltext_ready`; institution entries include `unit_code`. Counts exclude deleted records and unknown bundle identities. |
| `advisors?institution=&q=&degree=&limit=` | `institution` is exact, `q` is an advisor-name substring, `degree` is `doctoral` or `master`, default limit 30/max 100. Returns `items` with institution, advisor, total/doctoral/master counts, year range and ranked `{name,count}` major/keyword lists. |
| `resolve?id=...` | Resolve canonical identity, traditional FileName or `d.cnki.*`/full CNKI DOI through the WO-1 alias table. Ambiguous matches fail instead of choosing a paper. |
| `papers/ID/references?offset=0&limit=50&version=HASH` | PaperReferences protocol: `number` is a string, `state`, `version`, `total`, `expected_total`, `offset`, `limit`, `next_offset`, `items`, observation time and presence/error state. Default limit 50/max 100. Reads the selected immutable SQL snapshot; no subprocess or snapshot repair. |
| `papers/ID/references/ORDER?version=HASH` | `{number,version,item}`; missing paper, version or ordinal returns 404. An explicit historical version retains that snapshot's state/count. |
| `papers/ID/resources` | `{state,reading_ready,source_format,toc_count,resources:{caj,pdf,document}}`; PDF exposes reader/download URLs and document exposes its current version. |
| `papers/ID/document?version=HASH` | `{state,document}`. A ready document exposes only version/source/TOC/asset counts/fetched time and a local `body_url`. Parser paths and private provenance are not returned. |
| `papers/ID/body?version=HASH` | Version is mandatory. Server-cleaned HTML, native TOC anchors, TeX copy values and numeric citation attributes. |
| `papers/ID/assets/ASSET_ID?version=HASH` | Declared PNG/JPEG/WebP assets only, with matching signature and extension. SVG and undeclared files are rejected. |
| `papers/ID/files/pdf` | GET/HEAD standard PDF with signature and digest checks. Native inline viewing by default, `?download=1` for attachment. Single byte ranges and suffix ranges are supported. |
| `papers/ID/pdf/reader` | Minimal native-browser PDF reading page with a download link; no scripts, external frames or conversion. |

`fulltext_ready` and `has_fulltext` mean that at least one standard PDF or HTML
representation is ready. A PDF-only bundle therefore counts; HTML preparation
can remain `not_configured`. `has_document`/`reading_ready` mean HTML is ready.
An absent PDF does not hide an available HTML representation. A missing bundle
is `missing`, an unconfigured raw root is `not_configured`, and neither state
starts preparation. These are availability observations, not proof of visual
fidelity or metadata completeness. Invalid existing files fail explicitly.

Reference items preserve order/label/text/title/DOI and structured citation
fields. The adapter constructs same-site `ieee_paper`, `arxiv_paper` and
`cnki_paper` targets from numeric IDs, or an encoded `scholar` search URL. Stored
unsafe target URLs are never passed through. Latest failed observations can
still expose a retained successful version; explicitly selecting a snapshot
returns its published state. No reference endpoint calls the maintenance CLI,
updates matching results or performs a Scholar request.

Resource paths are derived from the catalog's `cnki_id`, using the WO-3 safe-key
algorithm. Manifest identity must match the paper, database code and optional
internal paper ID. GET never trusts manifest-supplied arbitrary paths. Directory
and file opens use descriptor-relative `O_NOFOLLOW` walks and require regular
files; symlinks, path traversal, missing versions and undeclared assets cannot
escape the configured root. Version-bound document/body/asset digests are
checked against the manifest. PDF reads additionally use
`pdf_file_stat(..., signature=True)` and bind its stat result to the open file.
PDF digest checks are cached only for the same inode, modification time, size
and expected digest. Bundle listing is bounded; it never truncates silently.

Bodies are sanitized again at the server boundary: active elements, event
handlers, external resources and styles are removed. Known local raster URLs
are rebuilt with the paper ID and selected version. Body/asset responses use
`Cache-Control: private, max-age=31536000, immutable` and ETag validation; mutable
status descriptors use no-store. Resource responses set Content-Type, nosniff,
same-origin referrer/frame policy and restrictive CSP. The PDF reading page
permits only same-site native PDF objects. Invalid input is 422, missing
resources/versions 404, identity/digest conflicts 409, invalid ranges 416 and
unavailable data/configuration 503, without private paths or traces.

## Provider extension and WO-4 handoff

The built-in implementation is `siftra.web.cnki_resources.LocalBundleProvider`.
Its read-only interface is `summary`, `ready_ids`, `document`, `body`, `asset`
and `pdf`; `Catalog(..., resources=provider)` and
`cnki.routes(..., resource_provider=provider)` permit explicit startup injection.
`resource_routes(catalog, provider)` binds the HTTP contract. A separate package
may implement this contract and register its existing `routes()` factory through
`siftra.web_resources`. Set `resource_backend: "external"` in the reader profile
to leave those resource routes to the explicitly enabled plugin, avoiding duplicate
route ownership. Coordinate injection for metadata availability queries as well.
GETs do not discover, install, select or configure plugins. This work order
registers no external provider and contacts no live service.

WO-4 acceptance covers the actual application mount, synthetic WO-3 packages,
SQLite read-only/index identity, MySQL driver-stub transaction/query behavior,
alias lookup, reference pagination/versioning, resource states, immutable
versions, PDF signatures/ranges and path/markup boundaries. Tests prohibit
network/subprocess calls during GET and compare files before/after reads.
A real MySQL deployment and real-paper browser acceptance remain WO-6 work.
The website development interpreter is kept in the isolated worktree because
the shared development interpreter link is unavailable; source/runtime profiles
and running services are unchanged.

```sh
PYTHONPATH=website/src:src python -m pytest \
  website/tests/test_cnki_reader.py \
  website/tests/test_cnki_resources_web.py \
  website/tests/test_cnki_bundle.py
```

WO-4 checkpoint: all 118 CNKI acceptance cases and the source-path guard pass.
The implementation stays on its isolated review branch; it has not been merged
back into the integrated baseline or deployed.

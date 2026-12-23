# CNKI thesis access (Skill 1.5.0)

CNKI is optional. Discover it through `capabilities.sources.cnki.enabled`.
Use `capabilities.sources.cnki.ensure` to discover the on-demand API. Search,
metadata and reading use the configured catalog and cache. An explicit ensure
requests a single selected thesis and reuses any active request for that paper.

| MCP tool | HTTP (GET under `/api/cnki` unless specified) | Helper command |
| --- | --- | --- |
| `search_cnki` | `/papers?q=...` | `cnki-search` |
| `resolve_cnki` | `/resolve?id=...` | `cnki-resolve` |
| `get_cnki_paper` | `/papers/{paper_id}` | `cnki-paper` |
| `get_cnki_advisors` | `/advisors` | `cnki-advisors` |
| `get_cnki_references` | `/papers/{paper_id}/references` | `cnki-references` |
| `get_cnki_resources` | `/papers/{paper_id}/resources` | `cnki-resources` |
| `read_cnki_content` | `/papers/{paper_id}/content` | `cnki-read` |
| `ensure_cnki_resources` | POST `/api/agent/v1/cnki/papers/{paper_id}/ensure` | `cnki-ensure` |
| `get_cnki_request` | GET `/api/agent/v1/cnki/requests/{request_id}` | `cnki-status` |

Search accepts `field=all|title|author|advisor|institution|major|keywords|abstract|clc|body`,
`degree=doctoral|master`, `institution`, exact `advisor`, `major`, `clc`,
`has_fulltext=1|0`, `year_from`, `year_to`, `terms=expand|exact`, `sort`, `limit`,
and the returned opaque `cursor`. The MCP search argument is `query`; HTTP uses `q`.
Unified search accepts `sources=ieee,arxiv,cnki`, maps `field=authors` to CNKI
`author`, and applies source filters only to their catalog. Omit sources for the
configured defaults. Unconfigured CNKI is ignored; unknown source names are errors.

References accept `offset`, `limit`, `version` and optional MCP/helper `order`.
Pin `version` while paging. Preserve explicit IEEE/arXiv/CNKI targets and the safe
Scholar fallback. Advisor aggregation uses `(institution, advisor)` identities,
not an external scholar profile. `query` filters advisor names (`q` over HTTP).

Reading accepts `format=markdown|text|html`, `limit=1000..48000`, `version` and
`cursor`. Follow `next_cursor` until null for full-paper work; every page is bound
to the same body hash, source identity, format and render version. Keep `version`
and section IDs in evidence citations. Inspect image counts and `warnings`.
`abstract_state=preview` is a truncated catalog abstract. When HTML is missing,
a ready vector PDF can return `document_source=cnki_pdf_text` with `page-N` block
IDs, even with `reading_ready=false`. Cite the physical PDF page. Body search
hits use `section_id=page=N`. Scans without usable text return
`409 content_not_ready` while the PDF remains available.

Check resources first. For a user-requested missing PDF, submit ensure with
`{"retry": false}`. Do not poll in a loop: on HTTP 202 (`queued`, `downloading`,
`staged`, `converting`), immediately report `queue` (`position`, `ahead_count`,
`eta_seconds` or `eta_unavailable_reason`) and the saved `request_id` so the user
decides when to re-check via `get_cnki_request` / `cnki-status --wait-seconds 0`.
On `ready`, refresh resources to obtain the PDF and read text when
available. Report `challenge_paused`, `unsupported_drm`, `unavailable`,
`failed` and `not_configured` as returned. Use `--retry` only for an explicit retry.

```sh
python scripts/siftra_client.py search-unified '低噪声放大器' --sources ieee,arxiv,cnki
python scripts/siftra_client.py cnki-search 'LNA' --degree doctoral --has-fulltext 1
python scripts/siftra_client.py cnki-paper 1
python scripts/siftra_client.py cnki-advisors --institution '示例大学'
python scripts/siftra_client.py cnki-references 1 --limit 50
python scripts/siftra_client.py cnki-resources 1
# For a user-requested PDF that is missing
python scripts/siftra_client.py cnki-ensure 1
python scripts/siftra_client.py cnki-status REQUEST_ID --wait-seconds 0
python scripts/siftra_client.py cnki-read 1 --format markdown --limit 12000
```

Numeric IDs above are examples; resolve a real paper on the configured site first.

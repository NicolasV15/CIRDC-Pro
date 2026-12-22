# CIRDC-Pro

[English](README.md) | [简体中文](README_CN.md)

**CIRDC-Pro** is a modern, self-hosted multi-source research literature platform that brings **IEEE Xplore**, **arXiv**, and **CNKI Theses** metadata together into a unified search, reading, citation, and **AI Agent (MCP + Skill)** workspace—backed by a durable metadata indexing engine in a single Git monorepo.

> **Compliance & Copyright Notice**: This public repository provides only the self-hosted literature indexing, reader, citation, and AI MCP software framework. It **does not bundle any third-party web scrapers, copyrighted full-text papers, or commercial datasets**. Upstream metadata collectors and reading-resource adapters are decoupled via explicit Python entry-point plugins (`cirdc.metadata_providers`, `cirdc.author_providers`, and `cirdc.web_resources`). Users are solely responsible for complying with the terms of service, licensing agreements, and institutional access policies of any data source they integrate.

---

## Interface Showcase

<table>
  <tr>
    <td colspan="2" align="center">
      <img src="website/docs/assets/screenshot-search.png" alt="CIRDC-Pro Unified Multi-Source Search" width="100%"/>
      <br/>
      <sub><strong>Unified Multi-Source Search</strong> — Query IEEE, arXiv, and CNKI theses side by side with curated venue families, equivalent spelling expansion, and batch citation/archive actions.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="website/docs/assets/screenshot-reader.png" alt="Paper Detail and Reading View" width="100%"/>
      <br/>
      <sub><strong>Paper Detail &amp; Reading Resources</strong> — KaTeX math rendering, version switching, cached HTML/document/TeX status, and enhanced document &amp; figure reading.</sub>
    </td>
    <td width="50%" align="center">
      <img src="website/docs/assets/screenshot-ai.png" alt="AI Access and Skill Integration" width="100%"/>
      <br/>
      <sub><strong>Native AI Access (<code>/developers/ai</code>)</strong> — One-click prompts for connecting the <code>cirdc-research</code> Skill or deploying a local instance, plus Hosted Streamable HTTP MCP.</sub>
    </td>
  </tr>
</table>

---

## Core Capabilities

| Area | Highlights |
| --- | --- |
| **Unified Multi-Source Search** | Search **IEEE**, **arXiv**, and **CNKI Theses** together or per catalog; exact DOI / article-number / arXiv-ID / thesis-ID lookup; curated venue families, arXiv category guides, CNKI CLC/degree/institution filters, full-text passage search (`field=body`), and optional IEEE search demotion tiers. |
| **Cross-Linked Versions & Details** | Ordered author identities, classified keywords, abstracts, **IEEE ↔ arXiv cross-linked versions**, references, paper citations, patent citations (Google Patents links), and in-library cited-by panels. |
| **Enhanced Reading Experience** | Responsive desktop & mobile reader, Chinese/English UI, 6 appearance presets + system theme, KaTeX math rendering, TOC navigation, vector document reading, and an upgraded document image viewer (zoom, rotation, backdrop, formatted download). |
| **Accounts, Favorites & Citations** | Self-registration and sign-in, synced reader preferences, personal favorites, individual or batch citation export (**BibTeX**, **IEEE**, **GB/T 7714**), and verified batch document ZIP archives. |
| **Native AI Agent & MCP Layer** | Public `/api/agent/v1` OpenAPI endpoints, hosted **Streamable HTTP MCP** (`/api/agent/v1/mcp`) sharing the reader process with zero local adapter, online **`cirdc-research` Skill (v1.6.0)**, durable on-demand resource receipts, and version-pinned Markdown/figure/document retrieval. |
| **Optional Reading Resource Plugins** | Pluggable `cirdc.web_resources` entry-point protocol for cached full-text bodies, figures, local document files, and on-demand acquisition (`POST ensure`)—cleanly separated from the public metadata repository. |
| **Metadata & Indexing Engines** | Resumable IEEE catalog/metadata/enrich CLI & stdio MCP (`src/cirdc/`), export-driven CNKI thesis shard ingestion (`cirdc.cnki`), MySQL/MariaDB strict schema verification, atomic JSON snapshots, and WAL + commit-generation SQLite FTS5 indexing. |
| **Loopback Administration** | Isolated admin routes and sessions restricted to `127.0.0.1`, covering account audit, crawl/index status & logs, preflight checks, CNKI inbox & shard ledger, read-only multi-node coordinator status, and optional resource provider settings. |

> Author profiles are optional and fetched only via an explicit single-author action; browsing author identities never triggers remote scraping. Reading files and full-text providers remain cleanly decoupled from the public source tree.

---

## System Architecture

<p align="center">
  <img src="website/docs/assets/architecture.svg" alt="CIRDC-Pro System Architecture" width="100%"/>
</p>

MySQL/MariaDB stores authoritative metadata, durable jobs, and strict schema identities (UUID-pinned). JSON snapshots preserve compatible `publicationInfo/` and `articleInfo/` layouts. The website runs an independent incremental indexer that projects searchable metadata and optional full-text passages into local SQLite FTS5 (using WAL mode and commit generations), while detail pages read authoritative metadata directly.

### Monorepo Layout

| Path | Responsibility |
| --- | --- |
| [src/cirdc/](src/cirdc/) | Long-lived Python metadata engine (IEEE + CNKI), CLI, and stdio MCP |
| [website/src/cirdc/web/](website/src/cirdc/web/) | Starlette/Uvicorn web API, auth/accounts, FTS5 indexer, and Hosted MCP |
| [website/web/](website/web/) | React + TypeScript + Vite frontend (KaTeX, image viewer, responsive UI) |
| [database/](database/) | Empty schema DDL ([schema.sql](database/schema.sql)) and table guide |
| [tools/](tools/) | Unified entrypoints: `setup.sh`, `cirdc`, `cnki`, `web`, `install-skill`, `check_release.py` |
| [docs/](docs/) & [website/docs/](website/docs/) | Bilingual user guides and technical references |
| [tests/](tests/) / [website/tests/](website/tests/) / [website/web/tests/](website/web/tests/) | Backend, Web API, and frontend behavior test suites |

> **Environment Isolation**: Both Python packages distribute as `cirdc-pro` and import `cirdc`. Always keep them in separate environments: `.venv` for the root metadata engine and `website/.venv-dev` for website development.

---

## Dual-Track Workflows

<p align="center">
  <img src="website/docs/assets/workflow.svg" alt="CIRDC-Pro Dual-Track Research and AI Agent Workflows" width="100%"/>
</p>

---

## AI Agent & Research Skill Integration

CIRDC-Pro ships with the **`cirdc-research`** Skill (`website/.agents/skills/cirdc-research/`) for multi-source paper search (IEEE, arXiv, CNKI), version-pinned full-text Markdown reading, figure/original-document retrieval, and resuming on-demand resource requests.

### Install the Native Skill from Source

Requires Python 3.10+ on the machine where your AI host discovers Skills:

```sh
sh tools/install-skill --agent codex
sh tools/install-skill --agent claude-code
# Or link into both Codex and Claude Code at once:
sh tools/install-skill --agent all
```

- Creates symlinks (`~/.agents/skills/cirdc-research` and/or `~/.claude/skills/cirdc-research`) pointing to the canonical checkout.
- Prompts for the target reader URL on first install (default `http://127.0.0.1:18088`), verifies the research API, and saves the selection in `~/.config/cirdc/research.json`.
- Scripted / remote install: `sh tools/install-skill --agent all --base-url https://papers.example.org`
- Update URL later: `sh tools/install-skill --configure` · Offline setup: add `--skip-check` · Remove links: add `--uninstall`.
- In Codex use `$cirdc-research`; in Claude Code run `/reload-skills` then `/cirdc-research`.

### Direct Hosted MCP & Online Skill

Any running CIRDC-Pro reader exposes these endpoints on the same process and port with zero extra daemon:

- **AI Access Guide UI**: `/developers/ai` (and `/llms.txt`)
- **Streamable HTTP MCP**: `/api/agent/v1/mcp`
- **Online Skill Instructions**: `/api/agent/v1/skills/cirdc-research/SKILL.md`
- **OpenAPI Schema**: `/api/agent/v1/openapi.json`

See [Agent API & Hosted MCP Guide](website/docs/agent-api.md) ([中文](website/docs/agent-api_CN.md)) and the [SSH / Remote Installation Reference](website/.agents/skills/cirdc-research/references/api.md#install-from-source-or-an-ssh-checkout).

---

## Quick Start: Website Reader & Admin

Clone the repository (requires Git, Python 3.12, `uv`, Node.js 22.12+, npm, and a MySQL/MariaDB database):

```sh
git clone https://github.com/NicolasV15/CIRDC-Pro.git
cd CIRDC-Pro
```

### 1. Build the Website Package & Frontend

```sh
sh tools/web setup
sh tools/web build
uv pip install --python website/.venv-dev/bin/python --reinstall-package cirdc-pro --no-deps ./website
```

### 2. Configure Private Profile & State

Copy [website/config.example.json](website/config.example.json) to a private path outside Git, point it at a reachable MySQL/MariaDB endpoint, and choose a local state directory:

```sh
export CIRDC_CONFIG=/path/to/private/reader.json
export CIRDC_WEB_STATE="$HOME/.local/state/cirdc-web-dev"
```

### 3. Initialize Accounts, Build Index, and Serve

For a fresh state directory, initialize an admin account and start the search indexer first (see [Website Guide](website/README.md) for per-role database profiles):

```sh
website/.venv-dev/bin/python -m cirdc.cli web init-users --username admin
CIRDC_CONFIG=/path/to/private/setup.json website/.venv-dev/bin/python -m cirdc.cli web init-index
CIRDC_CONFIG=/path/to/private/indexer.json website/.venv-dev/bin/python -m cirdc.cli web index
```

Start the local reader (and optionally the loopback-only admin workspace in another terminal):

```sh
sh tools/web serve --interface reader --host 127.0.0.1 --port 18090
sh tools/web serve --interface admin --host 127.0.0.1 --port 18091
```

Open `http://127.0.0.1:18090/` for the reader and `http://127.0.0.1:18091/admin/` for administration. Set `CIRDC_WEB_READER_AUTH=public` to enable anonymous read-only reader access while keeping admin authentication enforced.

---

## Metadata Maintenance Engine

### IEEE Metadata Backend (`tools/cirdc`)

Install into the isolated root environment `.venv`:

```sh
sh tools/setup.sh
sh tools/cirdc --help
```

Configure a local database or an SSH-forwarded shared target (profiles stay outside Git; templates in [config.example.json](config.example.json) and [config.ssh.example.json](config.ssh.example.json)):

```sh
# Local database profile
sh tools/cirdc config-init --output ~/.config/cirdc/targets/local.json
sh tools/cirdc --config ~/.config/cirdc/targets/local.json db-check --json
sh tools/cirdc --config ~/.config/cirdc/targets/local.json target-select --project "$PWD" --json

# Or existing shared collection via SSH alias
sh tools/cirdc target-init --ssh YOUR_SSH_ALIAS --remote-config '~/.config/cirdc/config.json' --output ~/.config/cirdc/targets/shared.json --workers 4 --json
sh tools/cirdc --config ~/.config/cirdc/targets/shared.json db-check --json
sh tools/cirdc --config ~/.config/cirdc/targets/shared.json target-select --project "$PWD" --json
```

> IEEE HTTP requests always run on the machine launching the worker; SSH provides database forwarding and remote JSON storage without altering network routing.

#### Empty Database & Strict Recognition

[database/schema.sql](database/schema.sql) defines the 10 empty tables. Provision a fresh local database with `.venv/bin/python tools/bootstrap_mysql.py --output ~/.config/cirdc/targets/new-local.json --data-root "$HOME/.local/share/cirdc/collection"`, or initialize an empty database explicitly via `db-check` and `db-init`. Schema validation enforces columns, defaults, indexes, InnoDB/utf8mb4, migrations, application identity, and pinned database UUID; legacy v2/v3 databases require explicit `db-init --adopt`. See [Database Guide](database/README.md) ([中文](database/README_CN.md)).

#### Maintenance Stages & Recovery

```sh
sh tools/cirdc doctor --json
sh tools/cirdc plan --publication PUBLICATION_ID --year YEAR --stage enrich --json
sh tools/cirdc update --publication PUBLICATION_ID --year YEAR --stage enrich --skip-import --skip-catalog --workers 4 --json
sh tools/cirdc status RUN_ID --json
sh tools/cirdc resume RUN_ID --workers 4 --json
sh tools/cirdc retry RUN_ID --workers 4 --json
sh tools/cirdc paper ARTICLE_NUMBER --json
```

| Stage | Responsibility |
| --- | --- |
| `catalog` | Discover journals & conference series and merge publication catalogs (run first on a new empty DB) |
| `metadata` | Update bibliographic fields and recheck scoped Early Access records |
| `enrich` | Fetch missing abstracts and classified keyword groups |
| `all` | Run all maintenance stages in sequence |

Optional extensions operate on explicit article IDs or reader demand without periodic full-catalog crawls: [References](docs/REFERENCES.md), [Paper Citations](docs/CITATIONS.md), and [Patent Citations](docs/PATENT_CITATIONS.md). Explicit relationship analysis is available via `sh tools/cirdc analyze`.

### CNKI Theses Engine (`tools/cnki`)

The independent `cirdc.cnki` package manages doctoral (`CDFD`) and master's (`CMFD`) thesis metadata using export-based ingestion (RefWorks, EndNote, NoteFirst XML, RIS, CSV/TSV, JSONL) with shard coverage ledgers, IC-core presets, four-level identity deduplication, and full-text paragraph search—without bypassing CAPTCHA or anti-automation controls. See [CNKI Maintenance Guide](docs/CNKI.md) ([中文](docs/CNKI_CN.md)).

---

## Development, Testing & Release Checks

| Component | Test Command | Build Command |
| --- | --- | --- |
| Metadata backend | `.venv/bin/python -m pytest` | `.venv/bin/python -m build` |
| Website API & frontend | `sh tools/web test` | `sh tools/web build` |

Run isolated database integration tests and public release redaction checks before publishing:

```sh
CIRDC_INTEGRATION=1 CIRDC_CONFIG=/path/to/private/test-profile.json .venv/bin/python -m pytest
(cd website && CIRDC_INTEGRATION=1 CIRDC_CONFIG=/path/to/private/website-test-profile.json .venv-dev/bin/python -m pytest)
.venv/bin/python tools/check_release.py --component all --private-profile /path/to/private/profile.json --private-values-file /path/to/private/release-values.json
```

All real hosts, IPs, SSH aliases, dataset paths, account lists, and credentials must remain outside Git in private profiles.

---

## Documentation Index

| Topic | English | 简体中文 |
| --- | --- | --- |
| Website Setup, Indexing & Deployment | [website/README.md](website/README.md) | [website/README_CN.md](website/README_CN.md) |
| Website Architecture, Access Control & Rollback | [website/docs/web.md](website/docs/web.md) | [website/docs/web_CN.md](website/docs/web_CN.md) |
| AI Agent API, Hosted MCP & Research Skill | [website/docs/agent-api.md](website/docs/agent-api.md) | [website/docs/agent-api_CN.md](website/docs/agent-api_CN.md) |
| arXiv Multi-Path Reading & Rendering | [website/docs/arxiv-reading.md](website/docs/arxiv-reading.md) | [website/docs/arxiv-reading_CN.md](website/docs/arxiv-reading_CN.md) |
| CNKI Reading, Vector Documents & Full-Text Search | [website/docs/cnki-reading.md](website/docs/cnki-reading.md) | [website/docs/cnki-reading_CN.md](website/docs/cnki-reading_CN.md) |
| Explicit Single-Author Profiles | [website/docs/authors.md](website/docs/authors.md) | [website/docs/authors_CN.md](website/docs/authors_CN.md) |
| Empty Database & Schema Contract | [database/README.md](database/README.md) | [database/README_CN.md](database/README_CN.md) |
| CNKI Theses Metadata Maintenance | [docs/CNKI.md](docs/CNKI.md) | [docs/CNKI_CN.md](docs/CNKI_CN.md) |
| Development & Runtime Workflow | [docs/LOCAL_REMOTE_WORKFLOW.md](docs/LOCAL_REMOTE_WORKFLOW.md) | — |
| Maintenance Lifecycle & Field Stages | [docs/MAINTENANCE_LIFECYCLE.md](docs/MAINTENANCE_LIFECYCLE.md) · [docs/METADATA_STAGES.md](docs/METADATA_STAGES.md) | — |
| Citations, References & Patent Extensions | [docs/REFERENCES.md](docs/REFERENCES.md) · [docs/CITATIONS.md](docs/CITATIONS.md) · [docs/PATENT_CITATIONS.md](docs/PATENT_CITATIONS.md) | — |
| Database Roles & IEEE Author API | [website/docs/database-access.md](website/docs/database-access.md) · [website/docs/ieee-author-api.md](website/docs/ieee-author-api.md) | — |

Project maintenance agents read [AGENTS.md](AGENTS.md), [CLAUDE.md](CLAUDE.md), and [.agents/skills/cirdc-maintenance/SKILL.md](.agents/skills/cirdc-maintenance/SKILL.md) (`.mcp.json` / `.codex/config.toml`).

---

## License & Acknowledgements

Licensed under the [MIT License](LICENSE). The IEEE metadata schema lineage originates from the open CIRDC descriptor work (Y. Zhang, Y. Li, S. Makonin, and R. Kumar, *IEEE Data Descriptions*, vol. 1, pp. 80–86, 2024, article 10716731).

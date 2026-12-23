# Siftra Website

[English](README.md) | [简体中文](README_CN.md) | [Project Overview](../README.md)

The **Siftra** *(formerly CIRDC-Pro)* website delivers a unified multi-source research library (**IEEE Xplore**, **arXiv**, and **CNKI Theses**), an isolated loopback administration workspace, and a native **AI Agent API & Hosted Streamable HTTP MCP** layer. This directory contains its React + TypeScript frontend and Starlette/Uvicorn Python API, maintained in the root Git repository.

> **Transition Compatibility (1 Release)**: Existing MySQL `cirdc_identity` tables require no migration. Legacy `CIRDC_*` environment variables, `cirdc.*` entry-point plugin groups, and `/api/agent/v1/skills/cirdc-research/*` routes remain silently supported for one release.

For long-lived metadata collection, use the [root metadata engine](../README.md#metadata-maintenance-engine); this package retains compatibility modules needed by existing administration workflows.

---

## Reader, Administrator & AI Capabilities

| Area | Capabilities |
| --- | --- |
| **Unified Search** | Search **IEEE**, **arXiv**, and **CNKI Theses** together or individually; exact DOI / article-number / arXiv-ID / thesis-ID lookup; curated IEEE venue families & optional demotion tiers; arXiv category guides; CNKI CLC/degree/institution filters; full-text paragraph search (`field=body`). |
| **Paper Details & Cross-Links** | Ordered author links, exact source-ID search, abstracts, classified keywords, **IEEE ↔ arXiv cross-linked versions**, references, paper & patent citations, and in-library cited-by panels. |
| **Enhanced Reading** | Responsive desktop & mobile layouts, Chinese/English UI, 6 appearance presets + system theme, KaTeX math rendering, TOC navigation, vector PDF reading, and upgraded image viewer (zoom, rotation, backdrop, formatted download). |
| **Accounts, Favorites & Citations** | Self-registration and sign-in, synced reader preferences, personal favorites, individual or batch citations (**BibTeX**, **IEEE**, **GB/T 7714**), and verified batch PDF ZIP archives. |
| **Optional Reading Resources** | Explicitly enabled `siftra.web_resources` providers supply cached bodies, figures, local PDFs, and on-demand acquisition (`POST ensure`); missing resources are reported transparently. |
| **AI Agent & Hosted MCP** | Public `/api/agent/v1` OpenAPI endpoints, Hosted Streamable HTTP MCP (`/api/agent/v1/mcp`), online `siftra-research` Skill (`/api/agent/v1/skills/siftra-research/SKILL.md`), `/developers/ai`, and `/llms.txt`—sharing the reader process and port with zero local adapter. |
| **Administration Workspace** | Loopback-only (`127.0.0.1`) admin interface with Argon2 + CSRF protection: account audit, crawl/index plans & logs, preflight checks, CNKI inbox & shard ledger, read-only multi-node coordinator status, and optional resource provider settings. |

Open `/developers/ai` on any running reader for two copyable Agent prompts: connect the `siftra-research` Skill to the current site, or clone and deploy a local Siftra instance bound to that new address. See [Agent API & Hosted MCP Guide](docs/agent-api.md) ([中文](docs/agent-api_CN.md)).

---

## Architecture & Source Layout

| Path | Responsibility |
| --- | --- |
| [web/src/](web/src/) | React + TypeScript reader, image viewer, accounts, and administration UI |
| [src/siftra/web/app.py](src/siftra/web/app.py) | Starlette API, reader/admin route isolation, static assets, and Hosted MCP |
| [src/siftra/web/index.py](src/siftra/web/index.py) | WAL + commit-generation SQLite FTS5 search projection, backfill, and incremental sync |
| [src/siftra/web/auth.py](src/siftra/web/auth.py) | Argon2 password hashes, sessions, self-registration, and account audit |
| [tests/](tests/) / [web/tests/](web/tests/) | Python/API and frontend test suites |
| [deploy/](deploy/) / [tools/deploy_web.sh](tools/deploy_web.sh) | Service templates and zero-surprise release/rollback workflow |

Paper details read authoritative metadata from MySQL/MariaDB directly; search reads the derived local SQLite FTS5 index. Account, session, receipt, and index state live outside the source tree under `SIFTRA_WEB_STATE`.

---

## Local Setup

Run all commands from the **repository root** unless noted. Requires Python 3.12, `uv`, Node.js 22.12+, npm, and a verified metadata database initialized through the root package. Keep `website/.venv-dev` separate from the root `.venv`.

### 1. Install & Build

```sh
sh tools/web setup
sh tools/web build
uv pip install --python website/.venv-dev/bin/python --reinstall-package siftra --no-deps ./website
```

The final command refreshes the development install so it serves the newly built frontend assets.

### 2. Configure Private Profile & State

Create a private profile from [config.example.json](config.example.json) with a reachable MySQL endpoint and filesystem paths (root CLI SSH target pointers are not translated automatically by the website loader):

```sh
export SIFTRA_CONFIG=/path/to/private/reader.json
export SIFTRA_WEB_STATE="$HOME/.local/state/siftra-web-dev"
```

Keep `SIFTRA_WEB_STATE` on local storage. Initial full-catalog search backfill requires at least 20 GiB free on the index volume.

### 3. Initialize Accounts & Run the Indexer

For a **new** website state directory:

```sh
website/.venv-dev/bin/python -m siftra.cli web init-users --username admin
```

Alternatively, omit `--username` and configure `web.bootstrap_users` in the private profile (at least one `admin` entry required). Prepare indexing with setup credentials, then run the indexer with its restricted account (see [database access roles](docs/database-access.md)):

```sh
SIFTRA_CONFIG=/path/to/private/setup.json website/.venv-dev/bin/python -m siftra.cli web init-index
SIFTRA_CONFIG=/path/to/private/indexer.json website/.venv-dev/bin/python -m siftra.cli web index
```

Use `--max-rows N` to bound initial backfill or `--once` to exit after one backfill/incremental pass.

### 4. Start Reader & Administrator

```sh
SIFTRA_CONFIG=/path/to/private/reader.json sh tools/web serve --interface reader --host 127.0.0.1 --port 18090
SIFTRA_CONFIG=/path/to/private/writer.json sh tools/web serve --interface admin --host 127.0.0.1 --port 18091
```

Open `http://127.0.0.1:18090/` (reader) and `http://127.0.0.1:18091/admin/` (admin). Set `SIFTRA_WEB_READER_AUTH=public` to allow anonymous read-only reader access; administrator login remains enforced on loopback.

---

## Testing, Building & Deployment

```sh
sh tools/web test
sh tools/web build
```

Isolated database integration tests (run inside `website/`):

```sh
cd website
SIFTRA_INTEGRATION=1 SIFTRA_CONFIG=/path/to/private/website-test-profile.json .venv-dev/bin/python -m pytest
```

Release to an **existing configured deployment** from the repository root:

```sh
SIFTRA_WEB_ROOT=/path/to/existing/deployment sh tools/web deploy RELEASE_ID
```

The deploy script builds a snapshot before stopping services, installs offline, preserves dependency/provider versions, and rolls back automatically if activation checks fail.

---

## Further Documentation

| Guide | English | 简体中文 |
| --- | --- | --- |
| Project Overview & Backend | [../README.md](../README.md) | [../README_CN.md](../README_CN.md) |
| Website Behavior, Search Consistency & Rollback | [docs/web.md](docs/web.md) | [docs/web_CN.md](docs/web_CN.md) |
| Direct Agent API, Hosted MCP & Online Skill | [docs/agent-api.md](docs/agent-api.md) | [docs/agent-api_CN.md](docs/agent-api_CN.md) |
| arXiv Multi-Path Reading & Rendering | [docs/arxiv-reading.md](docs/arxiv-reading.md) | [docs/arxiv-reading_CN.md](docs/arxiv-reading_CN.md) |
| CNKI Reading, Vector PDF & Full-Text Search | [docs/cnki-reading.md](docs/cnki-reading.md) | [docs/cnki-reading_CN.md](docs/cnki-reading_CN.md) |
| Explicit Single-Author Profiles | [docs/authors.md](docs/authors.md) | [docs/authors_CN.md](docs/authors_CN.md) |
| Database Roles & IEEE Author API | [docs/database-access.md](docs/database-access.md) · [docs/ieee-author-api.md](docs/ieee-author-api.md) | — |
| Shared Development / Runtime Workflow | [../docs/LOCAL_REMOTE_WORKFLOW.md](../docs/LOCAL_REMOTE_WORKFLOW.md) | — |

Licensed under [CC BY 4.0](LICENSE). Keep credentials, deployment profiles, account state, indexes, and document stores outside Git.

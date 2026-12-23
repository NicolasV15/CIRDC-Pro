# Empty Database & Schema Contract

[English](README.md) | [简体中文](README_CN.md) | [Project Overview](../README.md)

[schema.sql](schema.sql) contains `CREATE TABLE` statements only, with zero rows and zero deployment values. Provision your database and account outside this repository, import `schema.sql` using your database client, and then run `db-init`.

`db-init` writes the runtime application identity and migration metadata while keeping all business tables empty. Never copy a `siftra_identity` UUID from another database.

## Tables

| Table | Responsibility |
| --- | --- |
| `siftra_identity` | Application identifier, schema version, and generated database UUID (legacy `cirdc_identity` tables remain silently supported for one release) |
| `schema_migrations` | Applied migration versions |
| `venues` | Journal and conference series catalog metadata |
| `papers` | Article identifiers, bibliographic metadata, and field completion states |
| `paper_files` | Article-to-JSON mapping and stable ordering |
| `manifests` | Imported/exported content digests |
| `sync_cursors` | Partition coverage and resumable checkpoints |
| `runs` | Durable maintenance jobs, counters, heartbeats, and executors |
| `tasks` | Pending/running/done/failed task queue and attempt history |
| `exports` | Shared staging and atomic JSON publication acknowledgements |

All column definitions, primary/unique keys, defaults, and queue indexes are defined in [schema.sql](schema.sql) and validated against [src/siftra/schema_contract.json](../src/siftra/schema_contract.json). Keep [schema.sql](schema.sql) synchronized with `src/siftra/schema_ddl.py`. No data dump is included in the repository.

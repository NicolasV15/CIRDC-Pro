"""Explicit CNKI theses metadata CLI; query commands are read-only."""
import argparse
import json
import os
import shutil
import sys
import uuid
from pathlib import Path

from . import export, index, pipeline, references, shards
from .config import load, local_path
from .importers import SUPPORTED_FORMATS
from .layout import atomic_json, metadata_root
from .model import PaperIdentityError, encode
from .pipeline import import_local, import_mysql
from .probe import probe_endpoints
from .schema import connection, initialize, inspect
from .store import LocalStore, Store


def _diagnostic(exc):
    result = {'exception_type': type(exc).__name__}
    if isinstance(exc, ValueError):
        result['message'] = str(exc)[:500]
    if isinstance(exc, PaperIdentityError) and exc.paper_ids:
        result['paper_ids'] = exc.paper_ids
    return result


def _ensure_local_identity(config, path):
    if not config.get('database_id'):
        from siftra.profiles import save_private
        config.pop('_path', None)
        config['database_id'] = str(uuid.uuid4())
        save_private(path, config, overwrite=True)


def status(config):
    result = {
        'database': {'status': 'awaiting_provisioning' if config.get('mysql') else 'local_preview_only'},
        'index_path': config.get('index_path'),
        'metadata_directory': str(metadata_root(config)) if config.get('raw_root') else None,
    }
    if config.get('state_dir'):
        probe_file = Path(config['state_dir']) / 'probe.json'
        if probe_file.exists():
            result['last_probe'] = json.loads(probe_file.read_text(encoding='utf-8'))
    if config.get('index_path') and Path(config['index_path']).is_file():
        db = index.open_index(config['index_path'], readonly=True)
        try:
            counts = db.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN degree='doctoral' THEN 1 ELSE 0 END) AS doctoral, "
                "SUM(CASE WHEN degree='master' THEN 1 ELSE 0 END) AS master "
                "FROM documents WHERE deleted=0"
            ).fetchone()
            result['index'] = {'documents': counts[0], 'doctoral': counts[1] or 0, 'master': counts[2] or 0}
        finally:
            db.close()
    if not config.get('database_id') or not config.get('mysql'):
        return result
    store = Store(config)
    try:
        result['database'] = {'status': 'ready', 'name': config['mysql']['database'],
                              'identity': config['database_id']}
        result['jobs'] = store.query('SELECT id,kind,status,records,errors,updated_at,completed_at '
                                     'FROM jobs ORDER BY started_at DESC LIMIT 20')
        result['record_counts'] = store.query(
            "SELECT COUNT(*) AS papers, "
            "SUM(CASE WHEN degree='doctoral' THEN 1 ELSE 0 END) AS doctoral, "
            "SUM(CASE WHEN degree='master' THEN 1 ELSE 0 END) AS master "
            "FROM papers WHERE deleted=0"
        )[0]
        result['pending_index'] = store.query('SELECT COUNT(*) AS n FROM papers WHERE index_dirty=1')[0]['n']
        return result
    finally:
        store.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, help='Private CNKI profile, independent of IEEE/arXiv')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('initialize', 'db-check', 'doctor', 'status', 'rebuild-index', 'export'):
        sub.add_parser(name)
    for name in ('sync', 'sync-local'):
        sub.add_parser(name)
    for name in ('enrich', 'enrich-local'):
        cmd = sub.add_parser(name)
        cmd.add_argument('source')
    plan_cmd = sub.add_parser('shard-plan')
    plan_cmd.add_argument('--db-code', choices=shards.DB_CODES, required=True)
    plan_cmd.add_argument('--scope-type', choices=shards.SCOPE_TYPES, required=True)
    plan_cmd.add_argument('--scope-key', required=True)
    plan_cmd.add_argument('--year', type=int, default=0)
    plan_cmd.add_argument('--expected-total', type=int, required=True)
    plan_cmd.add_argument('--page-size', type=int, default=50)
    plan_cmd.add_argument('--query-desc', default='')
    plan_cmd.add_argument('--parent')
    batch_cmd = sub.add_parser('stage-batch')
    batch_cmd.add_argument('source')
    batch_cmd.add_argument('--shard', required=True)
    batch_cmd.add_argument('--items', required=True)
    batch_cmd.add_argument('--expected-total', type=int)
    batch_cmd.add_argument('--format', choices=SUPPORTED_FORMATS, default='auto')
    batch_cmd.add_argument('--allow-short-batch', action='store_true')
    batch_cmd.add_argument('--short-reason')
    shard_status_cmd = sub.add_parser('shard-status')
    shard_status_cmd.add_argument('shard', nargs='?')
    seed_cmd = sub.add_parser('seed-shards')
    seed_cmd.add_argument('--preset', default='ic-core')
    seed_cmd.add_argument('--page-size', type=int, default=50)
    seed_cmd.add_argument('--sync', action='store_true')
    seed_cmd.add_argument('--local', dest='local_preview', action='store_true')
    ingest_cmd = sub.add_parser('ingest-export')
    ingest_cmd.add_argument('source')
    ingest_cmd.add_argument('--format', choices=SUPPORTED_FORMATS, default='auto')
    ingest_cmd.add_argument('--local', dest='local_preview', action='store_true')
    ingest_cmd.add_argument('--allow-short-batch', action='store_true')
    ingest_cmd.add_argument('--short-reason')
    ingest_cmd.add_argument('--no-index', action='store_true')
    ingest_cmd.add_argument('--no-export', action='store_true')
    reference_cmd = sub.add_parser('references')
    reference_sub = reference_cmd.add_subparsers(dest='reference_command', required=True)
    for name in ('read', 'status'):
        cmd = reference_sub.add_parser(name)
        cmd.add_argument('paper_id', type=int)
        if name == 'read':
            cmd.add_argument('--offset', type=int, default=0)
            cmd.add_argument('--limit', type=int, default=50)
            cmd.add_argument('--version')
            cmd.add_argument('--order', type=int)
    link_cmd = sub.add_parser('link-references')
    link_cmd.add_argument('--paper-id', type=int)
    link_cmd.add_argument('--local', dest='local_preview', action='store_true')
    probe_cmd = sub.add_parser('probe')
    probe_cmd.add_argument('--interval', type=float, default=2.0)
    imp = sub.add_parser('import')
    imp.add_argument('source', help='CNKI export file or directory')
    imp.add_argument('--format', choices=SUPPORTED_FORMATS, default='auto')
    imp.add_argument('--no-index', action='store_true')
    imp.add_argument('--no-export', action='store_true')
    imp_local = sub.add_parser('import-local')
    imp_local.add_argument('source', help='CNKI export file or directory for local SQLite preview')
    imp_local.add_argument('--format', choices=SUPPORTED_FORMATS, default='auto')
    search_cmd = sub.add_parser('search')
    search_cmd.add_argument('query')
    search_cmd.add_argument('--field', default=None)
    search_cmd.add_argument('--terms', choices=('expand', 'exact'), default='expand')
    search_cmd.add_argument('--limit', type=int, default=20)
    paper_cmd = sub.add_parser('paper')
    paper_cmd.add_argument('cnki_id')
    args = parser.parse_args(argv)

    try:
        needs_db = args.command in ('db-check', 'doctor', 'import', 'rebuild-index', 'export', 'paper', 'sync', 'enrich')
        config = load(args.config, database=needs_db)
        if args.command == 'probe':
            value = probe_endpoints(interval_seconds=args.interval)
            if config.get('state_dir'):
                atomic_json(Path(config['state_dir']) / 'probe.json', value)
        elif args.command == 'shard-plan':
            shard_id = f'{args.db_code}/{args.scope_type}/{args.scope_key}/{args.year:04d}'
            value = shards.plan(config, shard_id, args.expected_total, page_size=args.page_size,
                                query_desc=args.query_desc, parent=args.parent)
        elif args.command == 'stage-batch':
            value = shards.stage_batch(config, args.source, args.shard, args.items,
                                       expected_total=args.expected_total, fmt=args.format,
                                       allow_short_batch=args.allow_short_batch, short_reason=args.short_reason)
        elif args.command == 'shard-status':
            value = shards.status(config, args.shard)
        elif args.command in ('seed-shards', 'ingest-export'):
            preview = args.local_preview or config.get('mode') == 'local_preview' or not config.get('mysql')
            if preview:
                if args.command == 'seed-shards':
                    if args.sync:
                        _ensure_local_identity(config, args.config)
                    value = pipeline.seed_shards_local(config, args.preset, page_size=args.page_size, sync=args.sync)
                else:
                    _ensure_local_identity(config, args.config)
                    value = pipeline.ingest_export_local(config, args.source, fmt=args.format,
                                                         allow_short_batch=args.allow_short_batch,
                                                         short_reason=args.short_reason)
            else:
                store = Store(load(args.config, database=True))
                try:
                    if args.command == 'seed-shards':
                        value = pipeline.seed_shards_mysql(store, args.preset, page_size=args.page_size, sync=args.sync)
                    else:
                        value = pipeline.ingest_export_mysql(
                            store, args.source, fmt=args.format, allow_short_batch=args.allow_short_batch,
                            short_reason=args.short_reason, reindex=not args.no_index, publish_jsonl=not args.no_export,
                        )
                finally:
                    store.close()
        elif args.command == 'status':
            value = status(config)
        elif args.command == 'initialize':
            if (config.get('mysql') or {}).get('database') in ('cirdc', 'cirdc_arxiv', 'siftra', 'siftra_arxiv'):
                raise ValueError('IEEE/arXiv database is not a valid CNKI target')
            db = connection(config['mysql'])
            try:
                identity = initialize(db)
            finally:
                db.close()
            from siftra.profiles import save_private
            config.pop('_path', None)
            config['database_id'] = identity
            save_private(args.config, config, overwrite=True)
            value = {'status': 'initialized', 'database_id': identity}
        elif args.command in ('db-check', 'doctor'):
            db = connection(config['mysql'])
            try:
                value = inspect(db, config['database_id'])
                if args.command == 'doctor':
                    raw = Path(config['raw_root'])
                    state = Path(config['state_dir'])
                    index_root = Path(config['index_path']).parent
                    state.mkdir(parents=True, exist_ok=True)
                    index_root.mkdir(parents=True, exist_ok=True)
                    checks = {
                        'raw_exists': raw.is_dir(),
                        'raw_writable': os.access(raw, os.W_OK),
                        'state_writable': os.access(state, os.W_OK),
                        'index_writable': os.access(index_root, os.W_OK),
                    }
                    with db.cursor() as cur:
                        cur.execute('SHOW VARIABLES LIKE %s', ('datadir',))
                        datadir = cur.fetchone()['Value']
                    local_path(datadir)
                    checks['mysql_local_storage'] = True
                    value.update(checks=checks, space={
                        'raw_free_bytes': shutil.disk_usage(raw).free,
                        'index_free_bytes': shutil.disk_usage(index_root).free,
                    })
                    if not all(checks.values()):
                        value['status'] = 'not_ready'
            finally:
                db.close()
            if value['status'] != 'ready':
                print(json.dumps(value, ensure_ascii=False, default=str))
                return 2
        elif args.command in ('import-local', 'sync-local', 'enrich-local'):
            _ensure_local_identity(config, args.config)
            if args.command == 'import-local':
                value = import_local(config, args.source, fmt=args.format)
            elif args.command == 'sync-local':
                value = pipeline.sync_local(config)
            else:
                value = pipeline.enrich_local(config, args.source)
        elif args.command == 'references':
            preview = config.get('mode') == 'local_preview' or not config.get('mysql')
            store = references.ReadView(config) if preview else Store(config)
            try:
                if args.reference_command == 'status':
                    value = references.status(store, args.paper_id)
                else:
                    value = references.read(store, args.paper_id, offset=args.offset, limit=args.limit,
                                            version=args.version, order=args.order)
            finally:
                store.close()
        elif args.command == 'link-references':
            preview = args.local_preview or config.get('mode') == 'local_preview' or not config.get('mysql')
            with shards.writer_lock(config):
                store = LocalStore(config) if preview else Store(config)
                try:
                    value = references.link_references(store, args.paper_id)
                finally:
                    store.close()
        elif args.command == 'search':
            value = index.search(config, args.query, args.limit, field=args.field, terms=args.terms)
        else:
            store = Store(config)
            try:
                if args.command == 'import':
                    value = import_mysql(
                        store, args.source, fmt=args.format,
                        reindex=not args.no_index, publish_jsonl=not args.no_export,
                    )
                elif args.command == 'sync':
                    value = pipeline.sync_mysql(store)
                elif args.command == 'enrich':
                    value = pipeline.enrich_mysql(store, args.source)
                elif args.command == 'rebuild-index':
                    value = pipeline.rebuild_index_mysql(store)
                elif args.command == 'export':
                    job_id = store.create_job('export', {'manual': True})
                    value = export.publish(store, job_id)
                elif args.command == 'paper':
                    value = store.paper(args.cnki_id)
            finally:
                store.close()
        print(json.dumps(value, indent=2, ensure_ascii=False, default=str))
        return 0
    except Exception as exc:  # noqa: BLE001 - sanitized CLI boundary
        details = {'status': 'failed', **_diagnostic(exc),
                   'code': getattr(exc, 'code', 'cnki_operation_failed')}
        print(encode(details), file=sys.stderr)
        return getattr(exc, 'exit_status', 1)


if __name__ == '__main__':
    raise SystemExit(main())

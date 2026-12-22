"""Shard ingestion, incremental synchronization and durable enrichment writeback."""
import hashlib
import json
import os
import tempfile
import uuid
from pathlib import Path

from . import export, index, references, shards
from .importers import iter_records
from .layout import metadata_root
from .model import (
    PaperIdentityError, checksum, clean_text, encode, merge_document, normalize, normalize_doi, split_list,
)
from .store import LocalStore


def _collect_files(target):
    path = Path(target).expanduser().resolve()
    if path.is_file():
        return [path]
    if path.is_dir():
        allowed = {'.txt', '.enw', '.xml', '.ris', '.csv', '.tsv', '.xls', '.xlsx', '.jsonl', '.ndjson'}
        files = sorted(p for p in path.rglob('*') if p.is_file() and p.suffix.lower() in allowed)
        if files:
            return files
    raise ValueError('no_supported_export_files')


def _item(doc):
    return normalize(doc, source=doc.get('metadata_source') or 'shard',
                     raw_ref=doc.get('raw_ref') or 'shard', raw_hash=doc.get('raw_hash') or checksum(doc),
                     trust_abstract_state=True)


def _archive(config, target, fmt, prepare_document=None):
    """Keep legacy imports as deterministic ADHOC shard snapshots."""
    files = _collect_files(target)
    count = 0
    with shards.writer_lock(config):
        for source in files:
            payload = source.read_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            suffix = source.suffix.lower()
            if suffix not in ('.txt', '.enw', '.xml', '.ris', '.csv', '.tsv', '.xls', '.xlsx', '.jsonl', '.ndjson'):
                suffix = '.txt'
            groups = {}
            for raw, raw_ref, raw_hash, detected in iter_records(source, fmt):
                doc = normalize(raw, source=detected, raw_ref=raw_ref, raw_hash=raw_hash)['document']
                shard_id = f'{doc["db_code"]}/ADHOC/default/{doc["degree_year"] or 0:04d}'
                shards.shard_key(shard_id)
                groups.setdefault(shard_id, []).append(doc)
                count += 1
            if not groups:
                raise ValueError('empty_export')
            shards.prepare_groups(groups, prepare_document)
            for shard_id, docs in groups.items():
                shard = shards.shard_key(shard_id)
                ref = (f'metadata/.evidence/batches/{shard["db_code"]}/'
                       f'ADHOC__default__{shard["year"]:04d}/0001-{len(docs):04d}_{digest[:12]}{suffix}')
                shards.atomic_bytes(shards.safe_path(config, ref), payload)
                for doc in docs:
                    fragment = doc['raw_ref'].split('#', 1)[-1]
                    doc['raw_ref'] = ref + '#' + fragment
                path = shards.safe_path(config, shards.relative_path(shard_id))
                if path.exists():
                    snapshot = shards.read(config, shard_id)
                else:
                    snapshot = {'schema_version': 1, 'shard': {**shards.shard_key(shard_id), 'query_desc': 'legacy import'},
                                'coverage': {'expected_total': 0, 'page_size': 50, 'batches': []}, 'records': []}
                merger = shards.RecordMerger(snapshot['records'])
                for doc in docs:
                    merger.add(doc)
                cov = snapshot['coverage']
                total = len(snapshot['records'])
                cov['expected_total'] = total
                if not any(batch['batch_id'] == digest for batch in cov['batches']):
                    cov['batches'].append(dict(batch_id=digest, item_range=[1, len(docs)],
                                              page_range=[1, (len(docs) + 49) // 50],
                                              covered_item_range=None, format=docs[0]['metadata_source'],
                                              parsed_records=len(docs), evidence_ref=ref, sha256=digest,
                                              ingested_at=shards.now()))
                # ADHOC has no source pagination claim: only the known import set is closed.
                for batch in cov['batches']:
                    batch['covered_item_range'] = None
                cov['batches'][-1]['covered_item_range'] = [1, total]
                shards.coverage(snapshot)
                shards.write(config, snapshot)
    return len(files), count


def _writeback(store):
    """A committed dirty row remains recoverable until every membership is published."""
    dirty = store.query(f'SELECT id,document FROM {store.table} WHERE shard_dirty=1 ORDER BY id')
    if not dirty:
        return 0
    docs_by_id = {row['id']: json.loads(row['document']) for row in dirty}
    dirty_ids = list(docs_by_id)
    paths = {}
    member_ids = set()
    for offset in range(0, len(dirty_ids), 500):
        chunk = dirty_ids[offset:offset + 500]
        placeholders = ','.join(['%s'] * len(chunk))
        for member in store.query(
            f'SELECT paper_id,path,ordinal FROM paper_files WHERE paper_id IN ({placeholders}) '
            'ORDER BY paper_id,ordinal',
            tuple(chunk),
        ):
            pid = member['paper_id']
            member_ids.add(pid)
            paths.setdefault(member['path'], []).append((pid, member['ordinal'], docs_by_id[pid]))
    updates = []
    for path, members in paths.items():
        if not path.startswith('articleInfo/') or not path.endswith('.json'):
            raise ValueError('invalid_paper_file_path')
        snapshot = shards.read(store.config, path[len('articleInfo/'):-5])
        for paper_id, ordinal, doc in members:
            if not 0 <= ordinal < len(snapshot['records']):
                raise ValueError('paper_file_ordinal_mismatch')
            current = snapshot['records'][ordinal]
            found = store.find_document(_item(current)['document'])
            if not found or found['id'] != paper_id:
                raise ValueError('paper_file_identity_mismatch')
            merged = merge_document({'document': current}, {'document': doc})
            merged['cnki_id'] = doc['cnki_id']
            snapshot['records'][ordinal] = merged
        digest = shards.write(store.config, snapshot, False)
        updates.append((path, snapshot, digest))
    if updates:
        catalog_path, catalog = shards._load_catalog(store.config)
        catalog_changed = False
        for _, snapshot, _ in updates:
            if shards._register(catalog, snapshot):
                catalog_changed = True
        if catalog_changed:
            shards.atomic_json(catalog_path, catalog)
    cleared_ids = sorted(member_ids)
    with store.transaction():
        for path, snapshot, digest in updates:
            store.record_manifest(path, snapshot, digest)
        # No membership means the row still needs its source shard to be synchronized.
        for offset in range(0, len(cleared_ids), 500):
            chunk = cleared_ids[offset:offset + 500]
            placeholders = ','.join(['%s'] * len(chunk))
            store.query(
                f'UPDATE {store.table} SET shard_dirty=0 WHERE id IN ({placeholders})',
                tuple(chunk),
            )
    return len(updates)


def _export_local(store):
    root = metadata_root(store.config)
    root.mkdir(parents=True, exist_ok=True)
    target = root / 'papers.jsonl'
    fd, temp_name = tempfile.mkstemp(prefix='.staging-', dir=root)
    staged = Path(temp_name)
    hasher = hashlib.sha256()
    total_bytes = 0
    count = 0
    try:
        with os.fdopen(fd, 'wb') as stream:
            last_id = None
            while True:
                if last_id is None:
                    rows = store.query('SELECT id,document,deleted FROM documents ORDER BY id LIMIT 500')
                else:
                    rows = store.query(
                        'SELECT id,document,deleted FROM documents WHERE id>%s ORDER BY id LIMIT 500',
                        (last_id,),
                    )
                if not rows:
                    break
                for row in rows:
                    line = (encode({'schema_version': 1, 'paper_id': row['id'],
                                    **json.loads(row['document']), 'deleted': bool(row['deleted'])}) + '\n').encode('utf-8')
                    stream.write(line)
                    hasher.update(line)
                    total_bytes += len(line)
                    count += 1
                last_id = rows[-1]['id']
            stream.flush()
            os.fsync(stream.fileno())
        digest = hasher.hexdigest()
        verify = hashlib.sha256()
        with staged.open('rb') as stream:
            for chunk in iter(lambda: stream.read(65536), b''):
                verify.update(chunk)
        if verify.hexdigest() != digest:
            raise ValueError('staging_checksum_mismatch')
        publish = True
        backup_dir = None
        backup_name = None
        if target.exists():
            prior_hash = hashlib.sha256()
            with target.open('rb') as stream:
                for chunk in iter(lambda: stream.read(65536), b''):
                    prior_hash.update(chunk)
            prior_digest = prior_hash.hexdigest()
            if prior_digest == digest:
                publish = False
            else:
                backup_dir = root / '.backups'
                backup_dir.mkdir(exist_ok=True)
                backup = backup_dir / (target.name + '.' + prior_digest)
                backup_name = backup.name
                if backup.exists():
                    check_hash = hashlib.sha256()
                    with backup.open('rb') as stream:
                        for chunk in iter(lambda: stream.read(65536), b''):
                            check_hash.update(chunk)
                    if check_hash.hexdigest() != prior_digest:
                        raise ValueError('backup_checksum_mismatch')
                    os.utime(backup, None)
                else:
                    with target.open('rb') as src, backup.open('xb') as dst:
                        for chunk in iter(lambda: src.read(65536), b''):
                            dst.write(chunk)
                        dst.flush()
                        os.fsync(dst.fileno())
        if publish:
            os.replace(staged, target)
            directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            if backup_dir is not None:
                shards._prune_backups(backup_dir, target.name, keep_name=backup_name)
    finally:
        staged.unlink(missing_ok=True)
    manifest = dict(schema_version=1, file='papers.jsonl', format='jsonl', status='available',
                    mode='local_preview', records=count, sha256=digest, bytes=total_bytes,
                    database_id=store.config['database_id'], generated_at=shards.now())
    shards.atomic_json(root / 'manifest.json', manifest)
    return manifest


def _publish(store, *, reindex=True, publish_jsonl=True):
    if store.is_local:
        total = store.query('SELECT COUNT(*) AS n FROM documents WHERE deleted=0')[0]['n']
        return ({'status': 'complete', 'documents': total}, _export_local(store) if publish_jsonl else None)
    idx = index.build(store, store.create_job('index', {'after_sync': True})) if reindex else None
    exported = export.publish(store, store.create_job('export', {'after_sync': True})) if publish_jsonl else None
    return idx, exported


def _sync(store, *, reindex=True, publish_jsonl=True):
    scanned = skipped = changed = imported = 0
    catalog_path, catalog = shards._load_catalog(store.config)
    catalog_changed = False
    # Keep committed pending metadata authoritative while ingesting any newer source snapshots.
    pending = {row['id']: json.loads(row['document']) for row in
               store.query(f'SELECT id,document FROM {store.table} WHERE shard_dirty=1')}
    for path, snapshot, digest in shards.snapshots(store.config, include_digest=True):
        scanned += 1
        if shards._register(catalog, snapshot):
            catalog_changed = True
        prior = store.query('SELECT sha256 FROM manifests WHERE path=%s', (path,))
        if prior and prior[0]['sha256'] == digest:
            skipped += 1
            continue
        ids = set()
        with store.transaction():
            store.query('DELETE FROM paper_files WHERE path=%s', (path,))
            for ordinal, doc in enumerate(snapshot['records']):
                item = _item(doc)
                existing = store.find_document(item['document']) if pending else None
                if existing and existing['id'] in pending:
                    merged = merge_document({'document': item['document']},
                                            {'document': pending[existing['id']]})
                    merged['cnki_id'] = pending[existing['id']]['cnki_id']
                    item = _item(merged)
                res = store.upsert(item, uuid.uuid4().hex, existing=existing)
                if res['paper_id'] in ids:
                    raise ValueError('duplicate_paper_in_shard')
                ids.add(res['paper_id'])
                store.query('INSERT INTO paper_files(path,paper_id,ordinal) VALUES (%s,%s,%s)',
                            (path, res['paper_id'], ordinal))
                imported += 1
                changed += int(res['changed'])
            store.record_manifest(path, snapshot, digest)
    if catalog_changed:
        shards.atomic_json(catalog_path, catalog)
    rewritten = _writeback(store)
    idx, exported = _publish(store, reindex=reindex, publish_jsonl=publish_jsonl)
    return dict(status='complete', mode='local_preview' if store.is_local else 'mysql',
                scanned=scanned, synced=scanned - skipped, skipped=skipped, imported=imported,
                changed=changed, rewritten=rewritten, recovered=rewritten if pending else 0, index=idx, export=exported)


def sync_local(config):
    with shards.writer_lock(config):
        store = LocalStore(config)
        try:
            return _sync(store)
        finally:
            store.close()


def sync_mysql(store, *, reindex=True, publish_jsonl=True):
    job_id = store.create_job('sync', {})
    try:
        with store.transaction():
            store.query("UPDATE jobs SET status='running' WHERE id=%s", (job_id,))
        with shards.writer_lock(store.config):
            result = _sync(store, reindex=reindex, publish_jsonl=publish_jsonl)
        with store.transaction():
            store.checkpoint(job_id, {'synced': result['synced']}, result['imported'])
            store.query("UPDATE jobs SET status='complete',completed_at=CURRENT_TIMESTAMP WHERE id=%s", (job_id,))
        return {**result, 'job_id': job_id}
    except Exception as exc:
        store.error(job_id, 'sync_failed', {'exception_type': type(exc).__name__})
        raise


def rebuild_index_mysql(store):
    """Serialize manual rebuilds with sync and enrich through index job completion."""
    with shards.writer_lock(store.config):
        with store.transaction():
            store.query('UPDATE papers SET index_dirty=1')
        job_id = store.create_job('index', {'rebuild': True})
        return index.build(store, job_id)


def seed_shards_local(config, preset='ic-core', *, page_size=50, sync=True):
    result = shards.seed_preset(config, preset, page_size=page_size)
    return {**result, **sync_local(config)} if sync else result


def seed_shards_mysql(store, preset='ic-core', *, page_size=50, sync=True):
    result = shards.seed_preset(store.config, preset, page_size=page_size)
    return {**result, **sync_mysql(store)} if sync else result


def ingest_export_local(config, source, fmt='auto', *, allow_short_batch=False, short_reason=None):
    store = LocalStore(config)
    try:
        routed = shards.route_export(config, source, fmt=fmt, allow_short_batch=allow_short_batch,
                                     short_reason=short_reason, prepare_document=store.import_identity)
    finally:
        store.close()
    return {**sync_local(config), 'routing': routed, 'imported': routed['records']}


def ingest_export_mysql(store, source, fmt='auto', *, allow_short_batch=False, short_reason=None,
                        reindex=True, publish_jsonl=True):
    with store.transaction():
        routed = shards.route_export(store.config, source, fmt=fmt, allow_short_batch=allow_short_batch,
                                     short_reason=short_reason, prepare_document=store.import_identity)
    synced = sync_mysql(store, reindex=reindex, publish_jsonl=publish_jsonl)
    return {**synced, 'routing': routed, 'imported': routed['records']}


def import_local(config, target, fmt='auto'):
    store = LocalStore(config)
    try:
        files, imported = _archive(config, target, fmt, store.import_identity)
    finally:
        store.close()
    return {**sync_local(config), 'files': files, 'imported': imported, 'errors': []}


def import_mysql(store, target, fmt='auto', *, reindex=True, publish_jsonl=True):
    with store.transaction():
        files, imported = _archive(store.config, target, fmt, store.import_identity)
    return {**sync_mysql(store, reindex=reindex, publish_jsonl=publish_jsonl),
            'files': files, 'imported': imported, 'errors': 0}


ENRICH_FIELDS = {'title', 'title_en', 'author', 'advisors', 'institution', 'major', 'degree',
                 'degree_year', 'issue_code', 'clc_codes', 'keywords', 'keywords_en',
                 'abstract', 'abstract_en', 'abstract_state', 'kns_filename', 'doi', 'db_code',
                 'cnki_url', 'fund', 'funds', 'fund_level', 'pages', 'language', 'enriched_sources',
                 'quote_count', 'download_count', 'pcsi', 'native_flags', 'album', 'special_topic',
                 'sub_topic', 'degree_type', 'advisor_ranks', 'publish_date', 'defense_date',
                 'page_count', 'file_size_kb', 'issn_or_cn', 'source_database', 'source_database_label'}
PATCH_FIELDS = ENRICH_FIELDS | {'references', 'reference_metadata'}
PATCH_KEYS = PATCH_FIELDS | {'paper_id', 'cnki_id', 'fields', 'source'}


def _load_patches(payload):
    value = json.loads(payload)
    if isinstance(value, dict) and set(value) == {'patches'}:
        value = value['patches']
    patches = value if isinstance(value, list) else [value]
    if not patches or any(not isinstance(patch, dict) for patch in patches):
        raise ValueError('invalid_enrich_patch')
    for patch in patches:
        if set(patch) - PATCH_KEYS:
            raise ValueError('unsupported_enrich_fields')
        fields = patch.get('fields', {key: val for key, val in patch.items() if key in PATCH_FIELDS})
        if not isinstance(fields, dict) or set(fields) - PATCH_FIELDS or not fields:
            raise ValueError('invalid_enrich_fields')
        if not patch.get('paper_id') and not patch.get('cnki_id'):
            raise ValueError('enrich_identity_required')
        if 'fields' in patch and set(patch) & PATCH_FIELDS:
            raise ValueError('mixed_enrich_fields')
        if 'abstract_state' in fields and fields['abstract_state'] not in ('complete', 'preview', 'pending'):
            raise ValueError('invalid_abstract_state')
        if 'paper_id' in patch and (type(patch['paper_id']) is not int or patch['paper_id'] < 1):
            raise ValueError('invalid_paper_id')
        if 'references' in fields or 'reference_metadata' in fields:
            meta = fields.get('reference_metadata', {})
            if not isinstance(meta, dict) or set(meta) - references.META_KEYS:
                raise ValueError('invalid_reference_metadata')
            try:
                references.validate(fields.get('references'), **meta)
            except ValueError as exc:
                if str(exc) == 'reference_empty_unconfirmed' and not meta:
                    raise ValueError('unsupported_enrich_fields:reference_empty_unconfirmed') from exc
                raise
    return patches


def _validate_enrich_identity(store, paper, document):
    """Check the normalized candidate before accepting any evidence from the batch."""
    # Resolve aliases first so an already claimed identifier reports both owners.
    matched = store.find_document(document)
    if not matched or matched['id'] != paper['id']:
        ids = (paper['id'], matched['id']) if matched else (paper['id'],)
        raise PaperIdentityError('enrich_identity_conflict', paper_ids=ids)

    # The pinned cnki_id also matches when a replacement DOI or KNS name is unclaimed.
    previous = paper['document']
    old_doi = normalize_doi(previous.get('doi'))
    old_kns = clean_text(previous.get('kns_filename')).lower()
    for existing, incoming in (
        (old_doi, document.get('doi')),
        (old_kns, document.get('kns_filename')),
    ):
        if existing and incoming and existing != incoming:
            raise PaperIdentityError('enrich_identity_conflict', paper_ids=(paper['id'],))


def _enrich(store, source):
    payload = Path(source).read_bytes()
    patches = _load_patches(payload)
    digest = hashlib.sha256(payload).hexdigest()
    prepared = []
    targets = set()
    reference_requests = []
    verified_shards = {}
    # Validate every target before accepting a multi-record patch transaction.
    for patch in patches:
        paper = store.paper(patch.get('cnki_id'), paper_id=patch.get('paper_id'))
        if not paper or paper['deleted']:
            raise ValueError('unknown_enrich_paper')
        if paper['id'] in targets:
            raise ValueError('duplicate_enrich_target')
        targets.add(paper['id'])
        members = store.query('SELECT path FROM paper_files WHERE paper_id=%s', (paper['id'],))
        if not members:
            raise ValueError('enrich_requires_shard_membership')
        if patch.get('paper_id') and patch.get('cnki_id'):
            alternate = store.paper(patch['cnki_id'])
            if not alternate or alternate['id'] != paper['id']:
                ids = (paper['id'], alternate['id']) if alternate else (paper['id'],)
                raise PaperIdentityError('enrich_identity_conflict', paper_ids=ids)
        for member in members:
            shard_path = member['path']
            if shard_path not in verified_shards:
                actual = hashlib.sha256(shards.safe_path(store.config, shard_path).read_bytes()).hexdigest()
                manifest = store.query('SELECT sha256 FROM manifests WHERE path=%s', (shard_path,))
                verified_shards[shard_path] = bool(manifest and actual == manifest[0]['sha256'])
            if not verified_shards[shard_path]:
                raise ValueError('enrich_requires_sync')
        fields = patch.get('fields', {key: val for key, val in patch.items() if key in PATCH_FIELDS})
        if 'references' in fields or 'reference_metadata' in fields:
            reference_requests.append((paper['id'], fields.get('references'), fields.get('reference_metadata', {})))
        raw = {**paper['document'], **{k: v for k, v in fields.items() if k in ENRICH_FIELDS}}
        raw['cnki_id'] = paper['cnki_id']
        raw['enriched_sources'] = list(dict.fromkeys(split_list(raw.get('enriched_sources')) + [patch.get('source') or 'fulltext_extract']))
        if 'abstract' in fields:
            # A new text must be classified unless the enrichment explicitly attests completeness.
            raw.pop('abstract_state', None)
            if 'abstract_state' in fields:
                raw['abstract_state'] = fields['abstract_state']
        ref = f'metadata/.evidence/enrich/{paper["id"]}/{digest[:12]}_patch.json'
        item = normalize(raw, source='enrich', raw_ref=ref, raw_hash=digest)
        _validate_enrich_identity(store, paper, item['document'])
        prepared.append(item)
    for item in prepared:
        path = shards.safe_path(store.config, item['raw_ref'])
        shards.atomic_bytes(path, payload)
    with store.transaction():
        for item in prepared:
            res = store.upsert(item, digest[:32])
            # Replaying an accepted patch also repairs an interrupted writeback.
            store.query(f'UPDATE {store.table} SET shard_dirty=1 WHERE id=%s', (res['paper_id'],))
    rewritten = _writeback(store)
    idx, exported = _publish(store)
    if reference_requests:
        from .reference_linker import ReferenceLinker
        reference_results = []
        attempted_ids = []
        try:
            with ReferenceLinker(store.config) as linker:
                for paper_id, items, meta in reference_requests:
                    attempted_ids.append(paper_id)
                    reference_results.append(
                        references.ingest(store, paper_id, items, linker=linker, mirror=False, **meta)
                    )
        finally:
            if attempted_ids:
                index.mirror_references(store, attempted_ids)
    else:
        reference_results = []
    complete = all(result['state'] in ('complete', 'no_data') for result in reference_results)
    return dict(status='complete' if complete else 'partial', enriched=len(prepared), rewritten=rewritten,
                index=idx, export=exported, references=reference_results)


def enrich_local(config, source):
    with shards.writer_lock(config):
        store = LocalStore(config)
        try:
            return _enrich(store, source)
        finally:
            store.close()


def enrich_mysql(store, source):
    with shards.writer_lock(store.config):
        return _enrich(store, source)

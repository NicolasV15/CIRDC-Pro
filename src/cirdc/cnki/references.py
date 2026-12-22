"""Independent immutable reference snapshots and explicit observation states.

Writers hold the dataset writer lock. Source/index failures retain the previous
version and count; only a declared empty-source observation can publish no_data.
"""
import hashlib
import json
import os
import re
import tempfile
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from . import index, shards
from .model import encode
from .reference_linker import ReferenceLinker, normalize_reference
from .schema import REFERENCE_COLUMNS

STATES = {'missing', 'queued', 'fetching', 'complete', 'no_data', 'unavailable',
          'partial', 'blocked', 'failed', 'disabled'}
SOURCES = {'fulltext_extract', 'c8_appinfo', 'cnki_export', 'manual'}
FAILURES = {'missing', 'queued', 'fetching', 'unavailable', 'blocked', 'failed', 'disabled'}
META_KEYS = {'state', 'source', 'expected_total', 'source_presence', 'empty_reason', 'error', 'version'}


def timestamp():
    return datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S.%f')


def validate(items, *, state=None, source='fulltext_extract', expected_total=None,
             source_presence='unknown', empty_reason=None, error=None, version=None):
    if not isinstance(source, str) or source not in SOURCES or (state is not None and (not isinstance(state, str) or state not in STATES)):
        raise ValueError('invalid_reference_state_or_source')
    if expected_total is not None and (type(expected_total) is not int or expected_total < 0):
        raise ValueError('invalid_reference_expected_total')
    if source_presence not in ('unknown', 'present', 'absent'):
        raise ValueError('invalid_reference_source_presence')
    if error is not None and (not isinstance(error, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', error)):
        raise ValueError('invalid_reference_error')
    if version is not None and (not isinstance(version, str) or not re.fullmatch(r'[a-f0-9]{32}', version)):
        raise ValueError('invalid_reference_version')
    if items is None and state in FAILURES:
        return [], state
    if not isinstance(items, list) or len(items) > 100000:
        raise ValueError('invalid_references')
    normalized = [normalize_reference(item, pos) for pos, item in enumerate(items, 1)]
    orders = sorted(item['order'] for item in normalized)
    if len(set(orders)) != len(orders):
        raise ValueError('duplicate_reference_order')
    if state in FAILURES:
        if normalized:
            raise ValueError('failure_reference_items_rejected')
        return [], state
    if not normalized:
        confirmed = expected_total == 0 and (
            source_presence == 'absent' and empty_reason == 'section_absent' or
            source_presence == 'present' and empty_reason == 'zero_count')
        if not confirmed or state not in (None, 'no_data'):
            raise ValueError('reference_empty_unconfirmed')
        return [], 'no_data'
    if state == 'no_data' or source_presence == 'absent' or empty_reason is not None:
        raise ValueError('reference_presence_conflict')
    if expected_total is not None and (len(orders) > expected_total or orders[-1] > expected_total):
        raise ValueError('reference_count_exceeds_expected')
    partial = orders != list(range(1, len(orders) + 1)) or expected_total is not None and len(orders) < expected_total
    if state == 'complete' and partial:
        raise ValueError('reference_count_mismatch')
    return sorted(normalized, key=lambda item: item['order']), state or ('partial' if partial else 'complete')


def status(store, paper_id):
    if type(paper_id) is not int or paper_id < 1:
        raise ValueError('invalid_paper_id')
    if not store.paper(paper_id=paper_id):
        raise ValueError('not_found')
    rows = store.query('SELECT * FROM cnki_reference_state WHERE paper_id=%s', (paper_id,))
    return rows[0] if rows else dict(paper_id=paper_id, state='missing', version=None, source=None,
                                     total=0, expected_total=None, source_presence='unknown',
                                     empty_reason=None, checked_at=None, error=None, job_id=None)


def _state(store, paper_id, state, *, source, version=None, total=None, expected_total=None,
           source_presence='unknown', empty_reason=None, error=None, job_id=None, checked_at=None):
    previous = status(store, paper_id)
    row = dict(paper_id=paper_id, state=state, version=previous['version'] if version is None else version,
               source=source, total=previous['total'] if total is None else total,
               expected_total=previous['expected_total'] if total is None else expected_total,
               source_presence=source_presence, empty_reason=empty_reason,
               checked_at=checked_at or timestamp(), error=error, job_id=job_id)
    with store.transaction():
        store.query('DELETE FROM cnki_reference_state WHERE paper_id=%s', (paper_id,))
        columns = REFERENCE_COLUMNS['cnki_reference_state']
        store.query('INSERT INTO cnki_reference_state(' + ','.join(columns) + ') VALUES (' +
                    ','.join(['%s'] * len(columns)) + ')', tuple(row[key] for key in columns))
    return row


def _version(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{32}', value):
        raise ValueError('invalid_reference_version')
    return value


def _snapshot(store, paper_id, version):
    _version(version)
    rows = store.query('SELECT * FROM cnki_reference_snapshots WHERE paper_id=%s AND version=%s', (paper_id, version))
    if not rows:
        raise ValueError('reference_version_not_found')
    row = rows[0]
    path = row['path']
    if not path.startswith('referenceInfo/') or not path.endswith('/' + version + '.json'):
        raise ValueError('invalid_reference_snapshot_path')
    data = shards.safe_path(store.config, path).read_bytes()
    if hashlib.sha256(data).hexdigest() != row['digest']:
        raise ValueError('reference_snapshot_checksum_mismatch')
    body = json.loads(data)
    if body['paper_id'] != paper_id or body['version'] != version or len(body['items']) != row['total']:
        raise ValueError('reference_snapshot_contract_mismatch')
    return row, body


def _immutable(path, body):
    data = (encode(body) + '\n').encode('utf-8')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.reference-staging-', dir=path.parent)
    staging = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if staging.read_bytes() != data:
            raise ValueError('reference_staging_checksum_mismatch')
        try:
            os.link(staging, path)
        except FileExistsError:
            if path.read_bytes() != data:
                raise ValueError('immutable_reference_version_conflict') from None
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        staging.unlink(missing_ok=True)
    return hashlib.sha256(data).hexdigest()


def ingest(store, paper_id, items, *, state=None, source='fulltext_extract', expected_total=None,
           source_presence='unknown', empty_reason=None, error=None, version=None,
           linker=None, mirror=True):
    """Publish one source observation; never mutate an existing version."""
    paper = store.paper(paper_id=paper_id)
    if not paper:
        raise ValueError('not_found')
    try:
        normalized, state = validate(items, state=state, source=source, expected_total=expected_total,
                                     source_presence=source_presence, empty_reason=empty_reason,
                                     error=error, version=version)
        if state in FAILURES:
            return _state(store, paper_id, state, source=source, source_presence=source_presence,
                          empty_reason=empty_reason, error=error)
        _state(store, paper_id, 'fetching', source=source, source_presence=source_presence)
        linked = []
        if normalized:
            if linker is not None:
                linked = [linker.link(item) for item in normalized]
            else:
                with ReferenceLinker(store.config) as own_linker:
                    linked = [own_linker.link(item) for item in normalized]
        content = dict(schema_version=1, paper_id=paper_id, cnki_id=paper['cnki_id'],
                       db_code=paper['db_code'], source=source, state=state, total=len(linked),
                       expected_total=expected_total, source_presence='present' if linked else source_presence,
                       empty_reason=empty_reason, items=linked)
        version = version or hashlib.sha256(encode(content).encode()).hexdigest()[:32]
        key = re.sub(r'[^A-Za-z0-9._-]', '_', paper['cnki_id'])
        relative = f'referenceInfo/{paper["db_code"]}/{key}/{version}.json'
        path = shards.safe_path(store.config, relative)
        body = {**content, 'version': version, 'fetched_at': timestamp()}
        # An orphaned file from a previous interrupted insert is also immutable.
        if path.exists():
            existing = json.loads(path.read_bytes())
            comparable = {k: v for k, v in existing.items() if k not in ('version', 'fetched_at')}
            if comparable != content or existing.get('version') != version:
                raise ValueError('immutable_reference_version_conflict')
            body = existing
        digest = _immutable(path, body)
        prior = store.query('SELECT digest,path FROM cnki_reference_snapshots WHERE paper_id=%s AND version=%s',
                            (paper_id, version))
        if prior and (prior[0]['digest'] != digest or prior[0]['path'] != relative):
            raise ValueError('immutable_reference_version_conflict')
        with store.transaction():
            if not prior:
                store.query('INSERT INTO cnki_reference_snapshots(paper_id,version,source,state,total,expected_total,fetched_at,digest,path) '
                            'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                            (paper_id, version, source, state, len(linked), expected_total, body['fetched_at'], digest, relative))
                ref_sql = ('INSERT INTO cnki_references(paper_id,version,ordinal,target_kind,target_id,ref_doi,ref_arxiv_id,ref_cnki_key,data) '
                           'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)')
                ref_rows = [
                    (paper_id, version, item['order'], item['target_kind'], item['target_id'], item['doi'],
                     item['arxiv_id'], item['cnki_key'], encode(item))
                    for item in linked
                ]
                if ref_rows:
                    if hasattr(store, 'many'):
                        store.many(ref_sql, ref_rows)
                    else:
                        for row_params in ref_rows:
                            store.query(ref_sql, row_params)
        return _state(store, paper_id, state, source=source, version=version, total=len(linked),
                      expected_total=expected_total, source_presence=content['source_presence'], empty_reason=empty_reason)
    except Exception as exc:
        message = str(exc).replace(':', '_')
        code = message if isinstance(exc, ValueError) and re.fullmatch(r'[a-z][a-z0-9_]{0,63}', message) else 'reference_write_failed'
        _state(store, paper_id, 'failed', source=source if isinstance(source, str) and source in SOURCES else 'manual', error=code)
        raise
    finally:
        if mirror:
            index.mirror_references(store, [paper_id])


def read(store, paper_id, *, offset=0, limit=50, version=None, order=None):
    if type(offset) is not int or type(limit) is not int or not 0 <= offset <= 10000000 or not 1 <= limit <= 100:
        raise ValueError('invalid_reference_page')
    if order is not None and (type(order) is not int or not 1 <= order <= 1000000):
        raise ValueError('invalid_reference_order')
    current = status(store, paper_id)
    out = {'number': str(paper_id), **{k: v for k, v in current.items() if k != 'paper_id'},
           'offset': offset, 'limit': limit, 'next_offset': None, 'items': []}
    selected = _version(version) if version is not None else current['version']
    if not selected:
        if order is not None:
            raise ValueError('reference_not_found')
        return out
    snapshot, body = _snapshot(store, paper_id, selected)
    if version is not None:
        out.update(state=snapshot['state'], error=None, checked_at=snapshot['fetched_at'])
    out.update(version=selected, total=snapshot['total'], expected_total=snapshot['expected_total'],
               snapshot_state=snapshot['state'])
    if order is not None:
        item = next((item for item in body['items'] if item['order'] == order), None)
        if not item:
            raise ValueError('reference_not_found')
        return {'number': str(paper_id), 'version': selected, 'item': item}
    out['items'] = body['items'][offset:offset + limit]
    end = offset + len(out['items'])
    out['next_offset'] = end if end < out['total'] else None
    return out


class ReadView:
    """CLI local reads never initialize, migrate or bind a writable index."""

    def __init__(self, config):
        import sqlite3
        self.config = config
        self.db = index.open_index(config['index_path'], readonly=True)
        try:
            if self.db.execute('SELECT database_id FROM identity').fetchall() != [(config['database_id'],)]:
                raise ValueError('Index identity mismatch')
            self.db.row_factory = sqlite3.Row
        except BaseException:
            self.db.close()
            raise

    def query(self, sql, params=()):
        return [dict(row) for row in self.db.execute(sql.replace('%s', '?'), params)]

    def paper(self, *, paper_id):
        rows = self.query('SELECT id,cnki_id FROM documents WHERE id=%s', (paper_id,))
        return rows[0] if rows else None

    def close(self):
        self.db.close()


def link_references(store, paper_id=None):
    if paper_id is not None:
        selected = [status(store, paper_id)]
    else:
        selected = store.query('SELECT * FROM cnki_reference_state WHERE version IS NOT NULL ORDER BY paper_id')
    results = []
    touched = []
    linker = None
    with ExitStack() as stack:
        try:
            for current in selected:
                if not current['version']:
                    continue
                _, body = _snapshot(store, current['paper_id'], current['version'])
                if body['items'] and linker is None:
                    linker = stack.enter_context(ReferenceLinker(store.config))
                touched.append(current['paper_id'])
                result = ingest(store, current['paper_id'], body['items'], source=body['source'], state=body['state'],
                                expected_total=body['expected_total'], source_presence=body['source_presence'],
                                empty_reason=body['empty_reason'], linker=linker, mirror=False)
                if current['state'] in FAILURES:
                    result = _state(store, current['paper_id'], current['state'], source=current['source'],
                                    source_presence=current['source_presence'], empty_reason=current['empty_reason'],
                                    error=current['error'], checked_at=current['checked_at'])
                results.append(result)
        finally:
            if touched:
                index.mirror_references(store, touched)
    return {'status': 'complete', 'processed': len(results), 'references': results}

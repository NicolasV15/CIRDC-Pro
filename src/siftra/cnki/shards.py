"""Durable shard snapshots, immutable source evidence and interval coverage."""
import hashlib
import json
import math
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .ic_taxonomy import INSTITUTION_TIERS, _INSTITUTIONS, _INSTITUTES
from .importers import iter_records
from .layout import metadata_root
from .model import (PaperIdentityError, aliases, compatible_identity, connector_title_variant,
                    encode, merge_document, normalize, split_list, thesis_identity_key)


def _ic_me28_cas_unit_scopes():
    codes_by_institution = {name: codes for name, codes, _ in _INSTITUTIONS + _INSTITUTES}
    institutions = INSTITUTION_TIERS['me_28'] + INSTITUTION_TIERS['cas_ic']
    scopes = tuple(dict.fromkeys(
        code.lower() for name in institutions for code in codes_by_institution[name].split()
    ))
    for code in scopes:
        if not re.fullmatch(r'[a-z0-9._-]{1,64}', code):
            raise ValueError(f'invalid CNKI unit code: {code!r}')
    return scopes


DB_CODES = ('CDFD', 'CMFD', 'CDMD', 'CJFD', 'CPFD')
SCOPE_TYPES = ('CLC', 'UNIT', 'TOPIC', 'ADHOC')
IC_CORE_CLC_SCOPES = {
    'TN4': ('TN40', 'TN41', 'TN42', 'TN43', 'TN45', 'TN47', 'TN49'),
    'TN3': ('TN30', 'TN31', 'TN32', 'TN36', 'TN37', 'TN38'),
    'TN7': ('TN70', 'TN71', 'TN72', 'TN73', 'TN74', 'TN75', 'TN76', 'TN77', 'TN78', 'TN79'),
}
IC_CORE_SCOPES = IC_CORE_CLC_SCOPES['TN4'] + IC_CORE_CLC_SCOPES['TN3'] + IC_CORE_CLC_SCOPES['TN7']
IC_ME28_CAS_UNIT_SCOPES = _ic_me28_cas_unit_scopes()
PRESETS = {
    'ic-core': {'db_codes': ('CDFD', 'CMFD'), 'scope_type': 'CLC',
                'scope_keys': IC_CORE_SCOPES, 'years': tuple(range(2015, 2027))},
    'ic-units-me28-cas': {
        'db_codes': ('CDFD', 'CMFD'),
        'scope_type': 'UNIT',
        'scope_keys': IC_ME28_CAS_UNIT_SCOPES,
        'years': tuple(range(2015, 2027)),
    },
}
_IC_CORE_PREFIXES = tuple(sorted(IC_CORE_SCOPES, key=len, reverse=True))
PRECISE_BATCH_RE = re.compile(
    r'^(?P<db>CDFD|CMFD|CDMD|CJFD|CPFD)_(?:(?P<stype>CLC|UNIT|TOPIC|ADHOC)_)?'
    r'(?P<skey>[A-Za-z0-9._-]{1,64})_(?P<year>\d{4})_(?P<start>\d+)-(?P<end>\d+)'
    r'_of_(?P<total>\d+)\.[A-Za-z0-9]+$', re.IGNORECASE,
)


def now():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def root(config):
    return Path(config['raw_root']).expanduser().resolve()


def safe_path(config, relative):
    base = root(config)
    path = (base / relative).resolve()
    if not path.is_relative_to(base) or path == base:
        raise ValueError('invalid_dataset_path')
    return path


def shard_key(value):
    parts = value.split('/')
    if len(parts) != 4:
        raise ValueError('invalid_shard_id')
    db_code, scope_type, scope_key, year = parts
    if (db_code not in DB_CODES or scope_type not in SCOPE_TYPES or
            not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', scope_key) or scope_key in ('.', '..') or
            not re.fullmatch(r'\d{4}', year) or not (year == '0000' or 1978 <= int(year) <= 2100)):
        raise ValueError('invalid_shard_id')
    return dict(shard_id=value, db_code=db_code, scope_type=scope_type, scope_key=scope_key, year=int(year))


def relative_path(shard_id):
    shard_key(shard_id)
    return 'articleInfo/' + shard_id + '.json'


@contextmanager
def writer_lock(config):
    import fcntl
    path = metadata_root(config) / '.writer.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


DEFAULT_MAX_BACKUPS = 2


def _prune_backups(backup_dir, filename, max_backups=DEFAULT_MAX_BACKUPS, *, keep_name=None):
    """Retain at most ``max_backups`` recent digest backups for ``filename``."""
    if max_backups is None or not backup_dir.is_dir():
        return
    limit = max(0, int(max_backups))
    prefix = filename + '.'
    candidates = []
    for entry in backup_dir.iterdir():
        if not entry.name.startswith(prefix) or not entry.is_file():
            continue
        suffix = entry.name[len(prefix):]
        if len(suffix) != 64 or any(ch not in '0123456789abcdef' for ch in suffix):
            continue
        candidates.append(entry)
    if len(candidates) <= limit:
        return
    candidates.sort(
        key=lambda entry: (entry.name == keep_name, entry.stat().st_mtime_ns, entry.name),
        reverse=True,
    )
    for stale in candidates[limit:]:
        stale.unlink(missing_ok=True)


def atomic_bytes(path, data, *, max_backups=DEFAULT_MAX_BACKUPS):
    """Verify staged bytes, retain the prior digest, then atomically publish."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()
    fd, name = tempfile.mkstemp(prefix='.staging-', dir=path.parent)
    staged = Path(name)
    backup_dir = None
    backup_name = None
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if hashlib.sha256(staged.read_bytes()).hexdigest() != digest:
            raise ValueError('staging_checksum_mismatch')
        if path.exists():
            prior = path.read_bytes()
            if prior == data:
                return digest
            backup_dir = path.parent / '.backups'
            backup_dir.mkdir(exist_ok=True)
            backup = backup_dir / (path.name + '.' + hashlib.sha256(prior).hexdigest())
            backup_name = backup.name
            if backup.exists():
                if backup.read_bytes() != prior:
                    raise ValueError('backup_checksum_mismatch')
                os.utime(backup, None)
            else:
                with backup.open('xb') as stream:
                    stream.write(prior)
                    stream.flush()
                    os.fsync(stream.fileno())
        os.replace(staged, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        if backup_dir is not None:
            _prune_backups(backup_dir, path.name, max_backups, keep_name=backup_name)
        return digest
    finally:
        staged.unlink(missing_ok=True)


def atomic_json(path, value):
    return atomic_bytes(path, (encode(value) + '\n').encode('utf-8'))


def _parse_snapshot(raw, shard_id):
    data = json.loads(raw.decode('utf-8'))
    if (data.get('schema_version') != 1 or data.get('shard', {}).get('shard_id') != shard_id or
            not isinstance(data.get('records'), list) or not isinstance(data.get('coverage'), dict)):
        raise ValueError('invalid_shard_snapshot')
    return data


def read_with_digest(config, shard_id):
    path = safe_path(config, relative_path(shard_id))
    raw = path.read_bytes()
    return _parse_snapshot(raw, shard_id), hashlib.sha256(raw).hexdigest()


def read(config, shard_id):
    path = safe_path(config, relative_path(shard_id))
    return _parse_snapshot(path.read_bytes(), shard_id)


def _load_catalog(config):
    path = safe_path(config, 'catalogInfo/shards.json')
    catalog = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'schema_version': 1, 'shards': {}}
    return path, catalog


def _register(catalog, snapshot):
    shard = snapshot['shard']
    shard_id = shard['shard_id']
    entry = {**shard, 'path': relative_path(shard_id), **snapshot['coverage']}
    if catalog['shards'].get(shard_id) == entry:
        return False
    catalog['shards'][shard_id] = entry
    return True


def _registry(config, snapshot):
    path, catalog = _load_catalog(config)
    if _register(catalog, snapshot):
        atomic_json(path, catalog)


def write(config, snapshot, update_catalog=True):
    shard_id = snapshot['shard']['shard_id']
    digest = atomic_json(safe_path(config, relative_path(shard_id)), snapshot)
    if update_catalog:
        _registry(config, snapshot)
    return digest


def _missing(limit, intervals):
    cursor = 1
    gaps = []
    for start, end in sorted(intervals):
        if start > cursor:
            gaps.append((cursor, min(start - 1, limit)))
        cursor = max(cursor, end + 1)
    if cursor <= limit:
        gaps.append((cursor, limit))
    return [(a, b) for a, b in gaps if a <= b and a <= limit]


def _ranges(intervals):
    return [f'{a}-{b}' for a, b in intervals]


def coverage(snapshot):
    cov = snapshot['coverage']
    total = cov['expected_total']
    count = len(snapshot['records'])
    if total is None:
        cov.update(collected_unique=count, missing_item_ranges=[], missing_page_ranges=[],
                   status='partial' if count else 'pending', updated_at=now())
        return cov
    intervals = [batch['covered_item_range'] for batch in cov['batches'] if batch.get('covered_item_range')]
    missing = _missing(total, intervals)
    size = cov['page_size']
    missing_pages = set()
    for start, end in missing:
        missing_pages.update(range((start - 1) // size + 1, (end - 1) // size + 2))
    page_gaps = []
    for page in sorted(missing_pages):
        if page_gaps and page == page_gaps[-1][1] + 1:
            page_gaps[-1] = (page_gaps[-1][0], page)
        else:
            page_gaps.append((page, page))
    cov.update(collected_unique=count, missing_item_ranges=_ranges(missing),
               missing_page_ranges=_ranges(page_gaps),
               status=('split' if total > 6000 else 'source_no_data' if total == 0 else
                       'complete' if not missing and count > 0 else 'partial'), updated_at=now())
    return cov


def _plan(config, shard_id, expected_total=None, page_size=50, query_desc='', parent=None, *, write_catalog=True):
    shard = shard_key(shard_id)
    if ((expected_total is not None and (not isinstance(expected_total, int) or expected_total < 0)) or
            not isinstance(page_size, int) or not 1 <= page_size <= 50):
        raise ValueError('invalid_shard_plan')
    path = safe_path(config, relative_path(shard_id))
    if path.exists():
        snapshot = read(config, shard_id)
        cov = snapshot['coverage']
        if cov['page_size'] != page_size:
            raise ValueError('page_size_conflict')
        if expected_total is not None and cov['expected_total'] != expected_total:
            if cov['expected_total'] is not None and any(b.get('covered_item_range') for b in cov['batches']):
                raise ValueError('expected_total_conflict')
            cov['expected_total'] = expected_total
            coverage(snapshot)
    else:
        snapshot = {'schema_version': 1, 'shard': {**shard, 'query_desc': query_desc},
                    'coverage': {'expected_total': expected_total, 'page_size': page_size, 'batches': []}, 'records': []}
        coverage(snapshot)
    if query_desc:
        snapshot['shard']['query_desc'] = query_desc
    if parent:
        shard_key(parent)
        if read(config, parent)['coverage']['status'] != 'split':
            raise ValueError('parent_is_not_split')
        snapshot['shard']['parent_shard_id'] = parent
    if write_catalog:
        write(config, snapshot)
    else:
        atomic_json(path, snapshot)
    return snapshot


def plan(config, shard_id, expected_total=None, **kwargs):
    with writer_lock(config):
        return _plan(config, shard_id, expected_total, **kwargs)


def plan_children(config, parent, children, *, page_size=None):
    """Atomically plan and register split child shards under one writer lock."""
    shard_key(parent)
    unique_children = list(dict.fromkeys(children))
    for child_id in unique_children:
        shard_key(child_id)
        if child_id == parent:
            raise ValueError('invalid_shard_plan')
    with writer_lock(config):
        parent_snapshot = read(config, parent)
        if parent_snapshot['coverage']['status'] != 'split':
            raise ValueError('parent_is_not_split')
        effective_page_size = parent_snapshot['coverage']['page_size'] if page_size is None else page_size
        if not isinstance(effective_page_size, int) or not 1 <= effective_page_size <= 50:
            raise ValueError('invalid_shard_plan')
        existing_set = {
            child_id for child_id in unique_children
            if safe_path(config, relative_path(child_id)).exists()
        }
        for child_id in existing_set:
            if read(config, child_id)['coverage']['page_size'] != effective_page_size:
                raise ValueError('page_size_conflict')
        path, catalog = _load_catalog(config)
        _register(catalog, parent_snapshot)
        created = 0
        existing = 0
        for child_id in unique_children:
            child_snapshot = _plan(
                config, child_id, expected_total=None, page_size=effective_page_size,
                parent=parent, write_catalog=False,
            )
            _register(catalog, child_snapshot)
            if child_id in existing_set:
                existing += 1
            else:
                created += 1
        atomic_json(path, catalog)
    return {'parent': parent, 'planned_total': len(unique_children),
            'created': created, 'existing': existing}


def seed_preset(config, preset='ic-core', *, page_size=50):
    if preset not in PRESETS:
        raise ValueError('unknown_shard_preset')
    if not isinstance(page_size, int) or not 1 <= page_size <= 50:
        raise ValueError('invalid_shard_plan')
    spec = PRESETS[preset]
    scope_type = spec['scope_type']
    shard_ids = [f'{db_code}/{scope_type}/{scope_key}/{year:04d}'
                 for db_code in spec['db_codes'] for scope_key in spec['scope_keys'] for year in spec['years']]
    with writer_lock(config):
        path, catalog = _load_catalog(config)
        existing = {shard_id for shard_id in shard_ids if safe_path(config, relative_path(shard_id)).exists()}
        # Reject incompatible plans before publishing any new snapshots.
        for shard_id in existing:
            if read(config, shard_id)['coverage']['page_size'] != page_size:
                raise ValueError('page_size_conflict')
        status_counts = {}
        for shard_id in shard_ids:
            snapshot = _plan(config, shard_id, page_size=page_size, query_desc=f'preset:{preset}', write_catalog=False)
            _register(catalog, snapshot)
            state = snapshot['coverage']['status']
            status_counts[state] = status_counts.get(state, 0) + 1
        atomic_json(path, catalog)
    return {'preset': preset, 'planned_total': len(shard_ids), 'created': len(shard_ids) - len(existing),
            'existing': len(existing), 'status_counts': status_counts}


class RecordMerger:
    """Index a shard once so batch ingestion scales with records and aliases."""

    def __init__(self, records):
        self.records = records
        self.lookup = {}
        self.theses = {}
        for ordinal, doc in enumerate(records):
            self._index(ordinal, doc)

    def _index(self, ordinal, doc):
        for key in aliases(doc):
            self.lookup.setdefault(key, set()).add(ordinal)
        if key := thesis_identity_key(doc):
            self.theses.setdefault(key, set()).add(ordinal)

    def add(self, incoming):
        matches = set()
        for kind, value in aliases(incoming):
            for ordinal in self.lookup.get((kind, value), ()):
                if kind == 'dedup_fingerprint' and not compatible_identity(self.records[ordinal], incoming):
                    continue
                matches.add(ordinal)
        if len(matches) > 1:
            raise PaperIdentityError('ambiguous_paper_aliases')
        if matches:
            ordinal = matches.pop()
            self.records[ordinal] = merge_document({'document': self.records[ordinal]}, {'document': incoming})
        else:
            if any(connector_title_variant(self.records[ordinal], incoming)
                   for ordinal in self.theses.get(thesis_identity_key(incoming), ())):
                raise PaperIdentityError('possible_duplicate_paper')
            ordinal = len(self.records)
            self.records.append(incoming)
        self._index(ordinal, incoming)
        self._index(ordinal, self.records[ordinal])


def merge_records(records, incoming):
    RecordMerger(records).add(incoming)


def stage_batch(config, source, shard_id, items, *, expected_total=None, fmt='auto',
                allow_short_batch=False, short_reason=None, return_batch=False, prepare_document=None):
    """Stage a numbered export, optionally returning its ledger entry with the snapshot."""
    if isinstance(items, str):
        if not re.fullmatch(r'\d+-\d+', items):
            raise ValueError('invalid_item_range')
        items = tuple(map(int, items.split('-')))
    start, end = items
    if start < 1 or end < start or end - start + 1 > 500:
        raise ValueError('invalid_item_range')
    if allow_short_batch and not (short_reason or '').strip():
        raise ValueError('short_batch_reason_required')
    with writer_lock(config):
        shard_key(shard_id)
        path = safe_path(config, relative_path(shard_id))
        if not path.exists():
            if expected_total is None:
                raise ValueError('expected_total_required')
            snapshot = _plan(config, shard_id, expected_total)
        else:
            snapshot = read(config, shard_id)
        cov = snapshot['coverage']
        total = cov['expected_total']
        if total is None:
            if expected_total is None:
                raise ValueError('expected_total_required')
            if not isinstance(expected_total, int) or expected_total < 0:
                raise ValueError('invalid_shard_plan')
            cov['expected_total'] = total = expected_total
        elif expected_total is not None and expected_total != total:
            raise ValueError('expected_total_conflict')
        if total > 6000:
            raise ValueError('shard_requires_split')
        if end > total:
            raise ValueError('item_range_exceeds_total')
        source = Path(source)
        payload = source.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        batch_id = hashlib.sha256(f'{shard_id}:{start}:{end}:{digest}'.encode()).hexdigest()
        shard = snapshot['shard']
        ref = _batch_ref(shard, f'{start:04d}-{end:04d}', digest, source)
        evidence = _save_batch_evidence(config, ref, payload)
        parsed = list(iter_records(evidence, fmt, ref_prefix=ref))
        documents = []
        for raw, raw_ref, raw_hash, detected in parsed:
            raw = dict(raw)
            if raw.get('db_code') and raw['db_code'].upper() != shard['db_code']:
                raise ValueError('batch_database_mismatch')
            raw['db_code'] = shard['db_code']
            item = normalize(raw, source=detected, raw_ref=raw_ref, raw_hash=raw_hash)
            if item['db_code'] != shard['db_code'] or (item['document']['degree_year'] or 0) != shard['year']:
                raise ValueError('batch_shard_mismatch')
            doc = item['document']
            documents.append(prepare_document(doc) if prepare_document else doc)
        count = len(documents)
        declared = end - start + 1
        if count > declared or count == 0 or (count < declared and end != total and not allow_short_batch):
            raise ValueError('batch_count_mismatch')
        merger = RecordMerger(snapshot['records'])
        for doc in documents:
            merger.add(doc)
        batch = dict(batch_id=batch_id, item_range=[start, end],
                     covered_item_range=[start, start + count - 1],
                     page_range=[(start - 1) // cov['page_size'] + 1, math.ceil(end / cov['page_size'])],
                     format=parsed[0][3], parsed_records=count, evidence_ref=ref,
                     sha256=digest, ingested_at=now())
        if count < declared:
            batch['short_reason'] = short_reason or 'source_final_batch_short'
        prior = next((old for old in cov['batches'] if old['batch_id'] == batch_id), None)
        if prior is None:
            cov['batches'].append(batch)
        coverage(snapshot)
        write(config, snapshot)
        return (snapshot, prior or batch) if return_batch else snapshot


def _batch_ref(shard, prefix, digest, source):
    suffix = source.suffix.lower()
    if not re.fullmatch(r'\.[a-z0-9]{1,10}', suffix):
        suffix = '.txt'
    return (f'metadata/.evidence/batches/{shard["db_code"]}/'
            f'{shard["scope_type"]}__{shard["scope_key"]}__{shard["year"]:04d}/'
            f'{prefix}_{digest[:12]}{suffix}')


def _save_batch_evidence(config, ref, payload):
    evidence = safe_path(config, ref)
    if evidence.exists() and evidence.read_bytes() != payload:
        raise ValueError('evidence_checksum_mismatch')
    atomic_bytes(evidence, payload)
    return evidence


def classify_record_shard(doc):
    db_code = doc.get('db_code') or 'CDMD'
    try:
        year = int(doc.get('degree_year') or 0)
    except (TypeError, ValueError, OverflowError):
        year = 0
    if not 1978 <= year <= 2100:
        year = 0
    codes = [code.upper() for code in split_list(doc.get('clc_codes'))]
    for code in codes:
        for key in _IC_CORE_PREFIXES:
            if code.startswith(key):
                return f'{db_code}/CLC/{key}/{year:04d}'
    for code in codes:
        match = re.match(r'^([A-Z]{1,3}\d{1,3})', code)
        if match:
            return f'{db_code}/CLC/{match[1]}/{year:04d}'
    unit = str(doc.get('unit_code') or '')
    if re.fullmatch(r'[A-Za-z0-9._-]{1,64}', unit) and unit not in ('.', '..'):
        return f'{db_code}/UNIT/{unit.lower()}/{year:04d}'
    return f'{db_code}/ADHOC/default/{year:04d}'


def route_export(config, source, *, fmt='auto', allow_short_batch=False, short_reason=None,
                 prepare_document=None):
    source = Path(source)
    match = PRECISE_BATCH_RE.match(source.name)
    if match:
        scope_type = (match['stype'] or 'CLC').upper()
        scope_key = match['skey']
        if scope_type == 'CLC':
            scope_key = scope_key.upper()
        elif scope_type == 'UNIT':
            scope_key = scope_key.lower()
        shard_id = f'{match["db"].upper()}/{scope_type}/{scope_key}/{match["year"]}'
        snapshot, batch = stage_batch(config, source, shard_id, (int(match['start']), int(match['end'])),
                                      expected_total=int(match['total']), fmt=fmt, return_batch=True,
                                      allow_short_batch=allow_short_batch, short_reason=short_reason,
                                      prepare_document=prepare_document)
        return {'mode': 'precise_batch', 'shards': [shard_id], 'records': batch['parsed_records'],
                'coverage': snapshot['coverage']}

    payload = source.read_bytes()
    if not payload.strip():
        raise ValueError('empty_export')
    digest = hashlib.sha256(payload).hexdigest()
    groups = {}
    for raw, raw_ref, raw_hash, detected in iter_records(source, fmt, ref_prefix='source', payload=payload):
        doc = normalize(raw, source=detected, raw_ref=raw_ref, raw_hash=raw_hash)['document']
        groups.setdefault(classify_record_shard(doc), []).append(doc)
    if not groups:
        raise ValueError('empty_export')
    with writer_lock(config):
        prepare_groups(groups, prepare_document)
        for shard_id, docs in sorted(groups.items()):
            shard = shard_key(shard_id)
            path = safe_path(config, relative_path(shard_id))
            adhoc = shard['scope_type'] == 'ADHOC'
            if path.exists():
                snapshot = read(config, shard_id)
            else:
                snapshot = {'schema_version': 1, 'shard': {**shard, 'query_desc': 'auto-routed export'},
                            'coverage': {'expected_total': 0 if adhoc else None, 'page_size': 50, 'batches': []},
                            'records': []}
            cov = snapshot['coverage']
            batch_id = hashlib.sha256(f'{shard_id}:auto:{digest}'.encode()).hexdigest()
            prior = next((batch for batch in cov['batches'] if batch['batch_id'] == batch_id), None)
            if prior:
                _save_batch_evidence(config, prior['evidence_ref'], payload)
                _registry(config, snapshot)
                continue
            ref = _batch_ref(shard, 'auto', digest, source)
            _save_batch_evidence(config, ref, payload)
            merger = RecordMerger(snapshot['records'])
            for doc in docs:
                doc['raw_ref'] = ref + '#' + doc['raw_ref'].split('#', 1)[1]
                merger.add(doc)
            batch = {'batch_id': batch_id, 'covered_item_range': None, 'format': docs[0]['metadata_source'],
                     'parsed_records': len(docs), 'evidence_ref': ref, 'sha256': digest, 'ingested_at': now(),
                     'routing_mode': 'auto_route'}
            cov['batches'].append(batch)
            if adhoc:
                total = len(snapshot['records'])
                cov['expected_total'] = total
                batch['covered_item_range'] = [1, total]
            coverage(snapshot)
            write(config, snapshot)
    return {'mode': 'auto_route', 'shards': sorted(groups), 'records': sum(map(len, groups.values()))}


def prepare_groups(groups, prepare_document):
    """Check all records from one export before publishing its routed shards."""
    batch = RecordMerger([])
    for docs in groups.values():
        for ordinal, doc in enumerate(docs):
            if prepare_document:
                docs[ordinal] = doc = prepare_document(doc)
            batch.add(doc)


def status(config, shard_id=None):
    if shard_id:
        snapshot = read(config, shard_id)
        return {'shard': snapshot['shard'], 'coverage': snapshot['coverage']}
    return _load_catalog(config)[1]


def snapshots(config, *, include_digest=False):
    base = safe_path(config, 'articleInfo')
    for path in sorted(base.glob('*/*/*/*.json')):
        relative = path.relative_to(root(config)).as_posix()
        shard_id = relative[len('articleInfo/'):-5]
        if include_digest:
            snapshot, digest = read_with_digest(config, shard_id)
            yield relative, snapshot, digest
        else:
            yield relative, read(config, shard_id)

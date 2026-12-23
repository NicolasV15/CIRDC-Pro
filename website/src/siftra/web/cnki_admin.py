"""Local CNKI ingestion receipts, shard coverage and atomic inbox delivery."""

import fcntl
import hashlib
import ipaddress
import json
import math
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pymysql
from starlette.concurrency import run_in_threadpool
from starlette.routing import Route

from . import cnki_acquisition

CHUNK_LIMIT = 8 * 1024 * 1024
FILE_LIMIT = 512 * 1024 * 1024
LANES = {
    'exports': {'.xml', '.txt', '.jsonl', '.csv', '.xls', '.xlsx'},
    'files': {'.caj', '.nh', '.kdh', '.pdf'},
}
IGNORED_SUFFIXES = ('.part', '.tmp', '.crdownload', '.ready', '.lock', '.receipt.json', '.error.json')
DB_HINTS = {
    'CDFD': '博士论文库', 'CMFD': '硕士论文库', 'CDMD': '学位论文库',
    'CJFD': '学术期刊库', 'CPFD': '会议论文库',
}
SHARD_STATUSES = ('complete', 'partial', 'empty_confirmed', 'pending', 'split')
INCOMPLETE = {'pending', 'partial', 'split'}
GROUPS = ('TN4', 'TN3', 'TN7', 'OTHER')
SCOPE = r'[A-Za-z0-9._-]{1,64}'
SHARD_ID = re.compile(rf'(?:{"|".join(DB_HINTS)})/(?:CLC|UNIT|TOPIC|ADHOC)/{SCOPE}/[0-9]{{4}}')
ABSOLUTE_PATH = re.compile(r"(?<![\w/])/(?![\s'\"]|$)|[A-Za-z]:[\\/]|\\\\")
JOB_FIELDS = ('kind', 'filename', 'status', 'duration_ms', 'completed_at',
              'error_code', 'paper_id', 'cnki_id', 'shards', 'records')
ERROR_FIELDS = ('filename', 'kind', 'error_code', 'diagnostic', 'quarantined_at', 'sha256')
INBOX_FIELDS = ('exports_pending', 'files_pending', 'processing_count', 'processed_today', 'quarantined_count')
TOTAL_FIELDS = ('exports_processed', 'files_processed', 'records_ingested', 'bundles_built', 'quarantined_total')
SERVICE = 'siftra-cnki-ingest.service'
LEGACY_SERVICE = 'cirdc-cnki-ingest.service'
COORDINATOR_SERVICE = 'siftra-cnki-coordinator.service'
LEGACY_COORDINATOR_SERVICE = 'cirdc-cnki-coordinator.service'
COORDINATOR_TOTAL_FIELDS = ('batches_received', 'records_received', 'empty_shards_confirmed',
                            'split_shards_reported', 'challenge_pauses')
COORDINATOR_NODE_STATES = ('idle', 'working', 'cooldown', 'challenge_paused', 'route_blocked', 'offline')
_ADDRESS_RE = re.compile(r'(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?!\d)')
_IPV6_RE = re.compile(r'(?<![A-Za-z0-9_:])(?:[a-fA-F0-9]{0,4}:){2,}[a-fA-F0-9]{0,4}(?![A-Za-z0-9_:])')
_SECRET_RE = re.compile(
    r"""(?i)(?:\bBearer\s+[A-Za-z0-9._~+/=-]+|\b(?:https?|socks5h?)://[^\s"'<>]+"""
    r"""|\bssh\s+[^\n"'<>]+|(?<![A-Za-z0-9._-])[\w.-]+@[\w.-]+"""
    r"""|\b(?:token|password|secret|cookie)\s*[:=]\s*[^\s,;}]+)"""
)


def _systemd_show(unit, *, user=True, runner=subprocess.run):
    command = ['systemctl']
    if user:
        command.append('--user')
    command.extend(['show', unit, '--property=LoadState,ActiveState,SubState', '--no-pager'])
    try:
        result = runner(command, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    props = {}
    for line in (result.stdout or '').splitlines():
        if '=' in line:
            key, value = line.split('=', 1)
            props[key.strip()] = value.strip()
    return props or None


def query_service_status(primary=SERVICE, legacy=LEGACY_SERVICE, *, user=True, runner=subprocess.run):
    """Query a systemd unit, falling back to its legacy unit only on explicit not-found."""
    candidates = (primary, legacy) if legacy and legacy != primary else (primary,)
    for index, unit in enumerate(candidates):
        props = _systemd_show(unit, user=user, runner=runner)
        if not props:
            return {
                'service': unit,
                'load_state': 'unknown',
                'active_state': 'unknown',
                'sub_state': None,
                'status': 'offline',
            }
        load_state = props.get('LoadState', '')
        if load_state == 'not-found':
            if index + 1 < len(candidates):
                continue
            return {
                'service': primary,
                'load_state': 'not-found',
                'active_state': 'inactive',
                'sub_state': None,
                'status': 'offline',
            }
        active_state = props.get('ActiveState', '') or 'unknown'
        return {
            'service': unit,
            'load_state': load_state or 'unknown',
            'active_state': active_state,
            'sub_state': props.get('SubState', '') or None,
            'status': active_state if active_state in ('active', 'activating', 'reloading') else 'offline',
        }
    return {
        'service': primary,
        'load_state': 'not-found',
        'active_state': 'inactive',
        'sub_state': None,
        'status': 'offline',
    }


def _json_object(path, *, limit=None):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return {}
            raw = stream.read() if limit is None else stream.read(limit + 1)
        if limit is not None and len(raw) > limit:
            return {}
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _configured_path(value):
    if isinstance(value, str) and value.strip():
        return Path(value).expanduser().resolve()
    return None


def _config():
    from ..compat import env_get
    name = (env_get('SIFTRA_CNKI_ADMIN_CONFIG', 'CIRDC_CNKI_ADMIN_CONFIG')
            or env_get('SIFTRA_CNKI_READER_CONFIG', 'CIRDC_CNKI_READER_CONFIG'))
    try:
        cfg = _json_object(Path(name).expanduser().resolve()) if name else {}
        inbox = _configured_path(cfg.get('inbox_dir'))
        if inbox is not None:
            return (inbox, _configured_path(cfg.get('state_dir')) or inbox.parent / 'state',
                    _configured_path(cfg.get('raw_root')))
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _basename(value):
    return ''.join(char for char in re.split(r'[/\\]', value)[-1] if char.isprintable()).lstrip('.')


def _safe_value(value):
    if isinstance(value, str):
        if not SHARD_ID.fullmatch(value) and ABSOLUTE_PATH.search(value):
            return '[路径已隐藏]'
        return ''.join(char for char in value if char.isprintable())[:2048]
    if isinstance(value, list):
        return [_safe_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _safe_value(item) for key, item in value.items()
                if re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', key)}
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _hide_ipv6(match):
    try:
        ipaddress.IPv6Address(match[0])
    except ValueError:
        return match[0]
    return '[地址已隐藏]'


def _clean_coord_text(value, *, limit=256):
    if not isinstance(value, str):
        return None
    text = ''.join(char if char.isprintable() else ' ' for char in value
                   if char.isprintable() or char.isspace()).strip()
    text = _ADDRESS_RE.sub('[地址已隐藏]', text)
    text = _IPV6_RE.sub(_hide_ipv6, text)
    text = _SECRET_RE.sub('[已隐藏]', text)
    # The snapshot contract uses this exact marker for a verification page.
    if text != 'url:/verify':
        text = _safe_value(text)
    if not isinstance(text, str):
        return None
    return text.strip()[:limit] or None


def _receipt(value, fields):
    result = {}
    for key in fields:
        item = value.get(key)
        if key == 'shards' and isinstance(item, list):
            result[key] = [_safe_value(shard) for shard in item if isinstance(shard, str)]
        elif isinstance(item, str):
            result[key] = _basename(item) if key == 'filename' else _safe_value(item)
        elif key in ('duration_ms', 'records', 'paper_id') and type(item) in (int, float):
            result[key] = _safe_value(item)
    return result


def _file_stats(directory):
    try:
        if directory.is_symlink():
            return
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name.startswith('.'):
                    continue
                try:
                    yield Path(entry.path), entry.stat(follow_symlinks=False)
                except OSError:
                    continue
    except OSError:
        return


def _pending_count(directory):
    return sum(stat.S_ISREG(info.st_mode) and not path.name.lower().endswith(IGNORED_SUFFIXES)
               for path, info in _file_stats(directory))


def _heartbeat(inbox, state):
    raw = _json_object(state / 'ingest-heartbeat.json')
    if raw:
        heartbeat = {key: _safe_value(raw[key]) if isinstance(raw.get(key), str) else None
                     for key in ('service', 'status', 'updated_at')}
        heartbeat['service'] = heartbeat['service'] or SERVICE
        heartbeat['status'] = heartbeat['status'] or 'offline'
        heartbeat['heartbeat_epoch'] = (_safe_value(raw['heartbeat_epoch'])
                                        if type(raw.get('heartbeat_epoch')) in (int, float) else None)
        for key in ('backpressure', 'circuit_breaker'):
            heartbeat[key] = _safe_value(raw.get(key))
        for key, fields in (('inbox', INBOX_FIELDS), ('totals', TOTAL_FIELDS)):
            section = raw.get(key)
            heartbeat[key] = {field: _count(section.get(field)) if isinstance(section, dict) else 0
                              for field in fields}
        jobs = raw.get('recent_jobs')
        return heartbeat, ([_receipt(job, JOB_FIELDS) for job in jobs[:20] if isinstance(job, dict)]
                           if isinstance(jobs, list) else [])

    processing = inbox / 'processing'
    probed = query_service_status(SERVICE, LEGACY_SERVICE)
    return {
        'service': probed['service'], 'status': probed['status'], 'updated_at': None, 'heartbeat_epoch': None,
        'inbox': {
            'exports_pending': _pending_count(inbox / 'exports'),
            'files_pending': _pending_count(inbox / 'files'),
            'processing_count': _pending_count(processing) + sum(
                _pending_count(path) for path, info in _file_stats(processing)
                if stat.S_ISDIR(info.st_mode) and not path.name.lower().endswith(IGNORED_SUFFIXES)),
            'processed_today': 0, 'quarantined_count': _pending_count(inbox / 'quarantine'),
        },
        'backpressure': None, 'circuit_breaker': None, 'totals': dict.fromkeys(TOTAL_FIELDS, 0),
    }, []


def _quarantine(inbox):
    candidates = ((info.st_mtime_ns, path) for path, info in _file_stats(inbox / 'quarantine')
                  if stat.S_ISREG(info.st_mode) and path.name.endswith('.error.json'))
    result = []
    for _, path in sorted(candidates, reverse=True)[:20]:
        value = _json_object(path, limit=64 * 1024)
        if value:
            value.setdefault('filename', path.name.removesuffix('.error.json'))
            result.append(_receipt(value, ERROR_FIELDS))
    return result


def _count(value):
    return value if type(value) is int and value >= 0 else 0


def _coordinator(state):
    raw = _json_object(state / 'coordinator-status.json', limit=64 * 1024)
    if not raw:
        probed = query_service_status(COORDINATOR_SERVICE, LEGACY_COORDINATOR_SERVICE)
        return {
            'configured': False, 'service': probed['service'], 'status': probed['status'],
            'paused': False, 'updated_at': None, 'heartbeat_epoch': None, 'leases_active': 0,
            'totals': dict.fromkeys(COORDINATOR_TOTAL_FIELDS, 0), 'nodes': [],
            'fulltext': cnki_acquisition.queue_counts(None),
        }

    totals_raw = raw.get('totals')
    nodes_raw = raw.get('nodes')
    nodes = []
    if isinstance(nodes_raw, list):
        for item in nodes_raw[:16]:
            if not isinstance(item, dict):
                continue
            node_id = _clean_coord_text(item.get('node_id'), limit=64)
            if not node_id or not re.fullmatch(SCOPE, node_id):
                continue
            raw_state = item.get('state')
            raw_shard = item.get('active_shard')
            task_kind = item.get('active_task_kind')
            last_seen_epoch = item.get('last_seen_epoch')
            nodes.append({
                'node_id': node_id,
                'label': _clean_coord_text(item.get('label'), limit=80) or node_id,
                'state': raw_state if raw_state in COORDINATOR_NODE_STATES else 'offline',
                'route_mode': _clean_coord_text(item.get('route_mode'), limit=64),
                'route_verified': item.get('route_verified') is True,
                'active_shard': raw_shard if (isinstance(raw_shard, str) and SHARD_ID.fullmatch(raw_shard)
                                              and not _ADDRESS_RE.search(raw_shard)) else None,
                'last_seen_at': _clean_coord_text(item.get('last_seen_at'), limit=64),
                'last_seen_epoch': _safe_value(last_seen_epoch) if type(last_seen_epoch) in (int, float) else None,
                'active_task_kind': task_kind if task_kind in ('fulltext_p0', 'metadata_p1') else None,
                'fulltext_downloaded': _count(item.get('fulltext_downloaded')),
                'fulltext_failed': _count(item.get('fulltext_failed')),
                'batches_uploaded': _count(item.get('batches_uploaded')),
                'records_exported': _count(item.get('records_exported')),
                'empty_confirmed': _count(item.get('empty_confirmed')),
                'challenge_reason': _clean_coord_text(item.get('challenge_reason'), limit=120),
                'takeover_available': item.get('takeover_available') is True,
            })

    heartbeat_epoch = raw.get('heartbeat_epoch')
    return {
        'configured': True,
        'service': _clean_coord_text(raw.get('service'), limit=80) or COORDINATOR_SERVICE,
        'status': _clean_coord_text(raw.get('status'), limit=32) or 'active',
        'paused': raw.get('paused') is True,
        'updated_at': _clean_coord_text(raw.get('updated_at'), limit=64),
        'heartbeat_epoch': _safe_value(heartbeat_epoch) if type(heartbeat_epoch) in (int, float) else None,
        'leases_active': _count(raw.get('leases_active')),
        'totals': {field: _count(totals_raw.get(field)) if isinstance(totals_raw, dict) else 0
                   for field in COORDINATOR_TOTAL_FIELDS},
        'nodes': nodes,
        'fulltext': cnki_acquisition.queue_counts(raw.get('fulltext')),
    }


def _group(scope):
    return next((group for group in GROUPS[:-1] if scope.upper().startswith(group)), 'OTHER')


def _ledger(root):
    if root is None:
        return []
    entries = _json_object(root / 'catalogInfo' / 'shards.json').get('shards')
    if not isinstance(entries, dict):
        return []
    result = []
    for shard_id, value in entries.items():
        if not isinstance(value, dict) or not SHARD_ID.fullmatch(shard_id):
            continue
        db_code, scope_type, scope_key, year = shard_id.split('/')
        status = value.get('status')
        ranges = value.get('missing_item_ranges')
        expected = value.get('expected_total')
        result.append({
            'shard_id': shard_id, 'db_code': db_code, 'scope_type': scope_type,
            'scope_key': scope_key, 'year': int(year), 'group': _group(scope_key),
            'status': status if status in (*SHARD_STATUSES, 'source_no_data') else 'pending',
            'collected_unique': _count(value.get('collected_unique')),
            'expected_total': expected if type(expected) is int and expected >= 0 else None,
            'missing_item_ranges': [item for item in ranges if isinstance(item, str)
                                    and re.fullmatch(r'[0-9]{1,12}-[0-9]{1,12}', item)]
            if isinstance(ranges, list) else [],
            'updated_at': _safe_value(value.get('updated_at')),
            'query_desc': _safe_value(value.get('query_desc')) if isinstance(value.get('query_desc'), str) else '',
        })
    return result


def _normalized(status):
    return 'empty_confirmed' if status == 'source_no_data' else status


def _shard_summary(items):
    status_counts = dict.fromkeys(SHARD_STATUSES, 0)
    counters = dict.fromkeys(('total', 'complete', 'partial', 'empty_confirmed', 'pending', 'collected_unique'), 0)
    groups = {group: dict(counters, group=group, expected_total=0) for group in GROUPS}
    years = {}
    for item in items:
        status = _normalized(item['status'])
        status_counts[status] += 1
        group, year = item['group'], item['year']
        year_counts = years.setdefault(year, dict(counters, year=year))
        for bucket in (groups[group], year_counts):
            bucket['total'] += 1
            bucket['collected_unique'] += item['collected_unique']
            if status != 'split':
                bucket[status] += 1
        groups[group]['expected_total'] += item['expected_total'] or 0
    return {'total': len(items), 'status_counts': status_counts, 'by_group': list(groups.values()),
            'by_year': [years[year] for year in sorted(years, reverse=True)]}


def _filters(params):
    scope = params.get('scope', '')
    db_code = params.get('db_code', '')
    status = params.get('status') or 'all'
    year = params.get('year')
    limit = params.get('limit', '100')
    offset = params.get('offset', '0')
    if (scope and not re.fullmatch(SCOPE, scope) or db_code and db_code not in DB_HINTS
            or status not in (*SHARD_STATUSES, 'source_no_data', 'incomplete', 'all')
            or year is not None and (not re.fullmatch(r'0|[0-9]{4}', year)
                                     or not (int(year) == 0 or 1978 <= int(year) <= 2100))
            or not re.fullmatch(r'[0-9]{1,4}', limit) or not 1 <= int(limit) <= 1000
            or not re.fullmatch(r'[0-9]+', offset)):
        raise ValueError('invalid_query')
    return scope.upper(), db_code, status, int(year) if year is not None else None, int(limit), int(offset)


def _matches(item, scope, db_code, status, year):
    raw_status = item['status']
    return ((not scope or item['scope_key'].upper().startswith(scope))
            and (not db_code or item['db_code'] == db_code)
            and (year is None or item['year'] == year)
            and (status == 'all' or status == raw_status or status == _normalized(raw_status)
                 or status == 'incomplete' and raw_status in INCOMPLETE))


def _next_range(item, status):
    if status in ('complete', 'empty_confirmed'):
        return ''
    if item['missing_item_ranges']:
        start, end = map(int, item['missing_item_ranges'][0].split('-'))
        if 1 <= start <= end:
            return f'{start}-{min(end, start + 499)}'
    start = item['collected_unique'] + 1
    return f'{start}-{start + 499}'


def _shard_hints(item):
    status = _normalized(item['status'])
    db, scope_type, scope, year = (item[key] for key in ('db_code', 'scope_type', 'scope_key', 'year'))
    if scope_type == 'CLC':
        query = f"CLC='{scope}*'"
    elif scope_type == 'UNIT':
        query = f"DU='{scope}'"
    else:
        query = item['query_desc'] or scope
    next_range = _next_range(item, status)
    filename_scope = scope if scope_type == 'CLC' else f'{scope_type}_{scope}'
    return dict(item, status=status, db_filter_hint=f'{DB_HINTS[db]} ({db})',
                kns_query_hint=f'{query} AND YE={year}', next_range_hint=next_range,
                suggested_filename_prefix=(f'{db}_{filename_scope}_{year:04d}_'
                                           f'{next_range or "1-500"}_of_{item["expected_total"] or "TOTAL"}.xml'))


class UploadError(Exception):
    def __init__(self, code, status, message=None):
        self.status = status
        self.payload = {'error': code}
        if message:
            self.payload['message'] = message


def _upload_params(request):
    def parameter(name, header):
        return request.query_params.get(name, request.headers.get(header, ''))

    filename = request.query_params.get('filename')
    if filename is None:
        filename = request.headers.get('x-upload-filename', '')
        try:
            filename = filename.encode('latin-1').decode('utf-8')
        except UnicodeError:
            pass  # ASGI exposes header bytes as Latin-1. Preserve legacy Latin-1 values too.
    filename = _basename(filename)
    if not filename:
        raise UploadError('invalid_filename', 422)
    extension = Path(filename).suffix.lower()
    lane = next((key for key, extensions in LANES.items() if extension in extensions), None)
    if lane is None:
        raise UploadError('unsupported_file_extension', 422, '不支持的文件扩展名。')
    upload_id = parameter('upload_id', 'x-upload-id')
    if not re.fullmatch(r'[0-9a-f]{32}', upload_id):
        raise UploadError('invalid_upload_id', 422)
    index, total = parameter('chunk_index', 'x-chunk-index'), parameter('total_chunks', 'x-total-chunks')
    if (not re.fullmatch(r'[0-9]{1,2}', index) or not re.fullmatch(r'[0-9]{1,2}', total)
            or not 0 <= int(index) < int(total) <= 64):
        raise UploadError('invalid_chunk_params', 422)
    return filename, lane, upload_id, int(index), int(total)


def _fit_filename(filename, suffix, limit):
    extension = Path(filename).suffix
    stem = filename[:-len(extension)]
    budget = limit - len((suffix + extension + '.ready').encode('utf-8'))
    clipped = stem.encode('utf-8')[:max(0, budget)].decode('utf-8', errors='ignore')
    if not clipped:
        raise UploadError('invalid_filename', 422)
    return clipped + suffix + extension


@contextmanager
def _upload_lock(path):
    # Waiters can hold the previous inode after completion has removed the lock name.
    while True:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode):
                raise UploadError('inbox_invalid', 503)
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                named = path.lstat()
            except FileNotFoundError:
                continue
            if (opened.st_dev, opened.st_ino) == (named.st_dev, named.st_ino):
                yield
                return


def _write_state(path, value):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                     prefix=path.name + '.', suffix='.tmp', delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _publish(part, directory, filename, digest, limit, fd):
    # Serialize name reservation and publication across different upload IDs.
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        counter = 0
        name = filename
        while os.path.lexists(directory / name) or os.path.lexists(directory / (name + '.ready')):
            counter += 1
            suffix = f'_{digest[:8]}' + (f'_{counter}' if counter > 1 else '')
            name = _fit_filename(filename, suffix, limit)
        final = directory / name
        if final.parent != directory or not final.is_relative_to(directory):
            raise UploadError('invalid_filename', 422)
        marker = directory / (name + '.ready')
        os.replace(part, final)
        try:
            ready = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except OSError:
            os.replace(final, part)
            raise
        try:
            os.fsync(ready)
            os.fsync(fd)
        finally:
            os.close(ready)
        return name
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _assemble(inbox, filename, lane, upload_id, index, total, chunk):
    for key in LANES:
        (inbox / key).mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = inbox / lane
    if directory.resolve() != directory:
        raise UploadError('inbox_invalid', 503)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        limit = min(240, os.fpathconf(fd, 'PC_NAME_MAX') - 24)
        filename = _fit_filename(filename, '', limit - len('_12345678'))
        lock = inbox / f'.{upload_id}.upload.lock'
        state = inbox / f'.{upload_id}.upload.json'
        part = inbox / f'.{upload_id}.uploading.part'
        with _upload_lock(lock):
            try:
                return _append_chunk(part, state, directory, fd, limit, filename, lane,
                                     upload_id, index, total, chunk)
            finally:
                if not os.path.lexists(state):
                    lock.unlink(missing_ok=True)
    finally:
        os.close(fd)


def _append_chunk(part, state, directory, fd, limit, filename, lane, upload_id, index, total, chunk):
    identity = {'filename': filename, 'lane': lane, 'total_chunks': total}
    previous = 0
    if index:
        progress = _json_object(state, limit=64 * 1024)
        previous = progress.get('bytes_written')
        if (any(progress.get(key) != value for key, value in identity.items())
                or progress.get('next_chunk') != index or type(previous) is not int or previous < 0):
            raise UploadError('chunk_out_of_order', 409)
    else:
        state.unlink(missing_ok=True)

    written = previous + len(chunk)
    if written > FILE_LIMIT or written == 0 and index == total - 1:
        part.unlink(missing_ok=True)
        state.unlink(missing_ok=True)
        if written > FILE_LIMIT:
            raise UploadError('file_too_large', 413)
        raise UploadError('empty_file', 422)

    flags = os.O_CREAT | os.O_TRUNC if index == 0 else 0
    try:
        part_fd = os.open(part, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | flags, 0o600)
    except FileNotFoundError:
        raise UploadError('chunk_out_of_order', 409) from None
    with os.fdopen(part_fd, 'r+b') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size < previous:
            raise UploadError('chunk_out_of_order', 409)
        # The journal is authoritative if a prior write stopped before the state advanced.
        stream.truncate(previous)
        stream.seek(previous)
        stream.write(chunk)
        stream.flush()
        os.fsync(stream.fileno())
        if index == total - 1:
            stream.seek(0)
            checksum = hashlib.sha256()
            while block := stream.read(1024 * 1024):
                checksum.update(block)
            digest = checksum.hexdigest()
    if index < total - 1:
        _write_state(state, dict(identity, next_chunk=index + 1, bytes_written=written))
        return {'status': 'chunk_received', 'upload_id': upload_id, 'chunk_index': index,
                'total_chunks': total, 'lane': lane, 'bytes_received': written}, 202

    name = _publish(part, directory, filename, digest, limit, fd)
    state.unlink(missing_ok=True)
    return {'status': 'queued', 'upload_id': upload_id, 'lane': lane, 'filename': name,
            'bytes': written, 'sha256': digest, 'ready_marker': True}, 201


def routes(accounts, response):
    def overview(request):
        cfg = _config()
        queue = cnki_acquisition.overview(None)
        if cfg is None:
            return response({'enabled': False, 'reason': 'inbox_dir_not_configured', 'fulltext_queue': queue})
        inbox, state, root = cfg
        heartbeat, jobs = _heartbeat(inbox, state)
        return response({'enabled': True, 'heartbeat': heartbeat, 'recent_jobs': jobs,
                         'coordinator': _coordinator(state), 'fulltext_queue': queue,
                         'quarantine_errors': _quarantine(inbox), 'shards_summary': _shard_summary(_ledger(root))})

    def fulltext_overview(request):
        return response({'enabled': True, **cnki_acquisition.overview(None)})

    def submit_fulltext(paper_ids, retry, username):
        from ..compat import env_get
        from .cnki import Catalog

        catalog = None
        for primary_key, legacy_key in (
            ('SIFTRA_CNKI_READER_CONFIG', 'CIRDC_CNKI_READER_CONFIG'),
            ('SIFTRA_CNKI_ADMIN_CONFIG', 'CIRDC_CNKI_ADMIN_CONFIG'),
        ):
            name = env_get(primary_key, legacy_key)
            cfg = _json_object(Path(name).expanduser().resolve()) if name else {}
            if cfg.get('index_path') or cfg.get('mysql'):
                try:
                    catalog = Catalog(cfg)
                except (ValueError, OSError, RuntimeError):
                    continue
                break
        results = []
        for paper_id in paper_ids:
            paper = None
            if catalog is not None:
                try:
                    paper = catalog.paper(paper_id=paper_id)
                except (OSError, ValueError, RuntimeError, OverflowError, sqlite3.Error, pymysql.MySQLError):
                    # Metadata is optional for this admin entry point.
                    catalog = None
            try:
                result = cnki_acquisition.ensure_paper(None, paper or {'paper_id': paper_id},
                                                       origin='admin', retry=retry)
            except cnki_acquisition.AcquisitionError as exc:
                result = {'paper_id': str(paper_id), 'state': 'failed', 'error': exc.code}
            results.append(result)
            accounts.audit(username, 'cnki_fulltext_ensure', str(paper_id),
                           f"retry={str(retry).lower()} state={result['state']}")
        return results

    async def fulltext_ensure(request):
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 8192:
                return response({'error': 'request_too_large'}, 413)
            raw.extend(chunk)
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return response({'error': 'invalid_request'}, 422)
        if (not isinstance(data, dict) or ('paper_id' in data) == ('paper_ids' in data)
                or type(data.get('retry', False)) is not bool):
            return response({'error': 'invalid_request'}, 422)
        ids = [data['paper_id']] if 'paper_id' in data else data['paper_ids']
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 50
                or any(type(paper_id) is not int or paper_id <= 0 for paper_id in ids)
                or len(set(ids)) != len(ids)):
            return response({'error': 'invalid_paper_ids'}, 422)
        items = await run_in_threadpool(submit_fulltext, ids, data.get('retry', False),
                                        request.state.user['username'])
        return response({'items': items})

    def shards(request):
        cfg = _config()
        if cfg is None:
            return response({'enabled': False, 'items': [], 'total': 0})
        try:
            *filters, limit, offset = _filters(request.query_params)
        except ValueError:
            return response({'error': 'invalid_query'}, 422)
        items = [item for item in _ledger(cfg[2]) if _matches(item, *filters)]
        items.sort(key=lambda item: (-item['year'], item['db_code'], item['scope_key'], item['shard_id']))
        return response({'enabled': True, 'total': len(items), 'limit': limit, 'offset': offset,
                         'items': [_shard_hints(item) for item in items[offset:offset + limit]]})

    async def upload(request):
        cfg = await run_in_threadpool(_config)
        if cfg is None:
            return response({'error': 'cnki_admin_not_configured', 'message': '知网管理投递目录尚未配置。'}, 503)
        try:
            params = _upload_params(request)
            chunk = bytearray()
            async for data in request.stream():
                if len(chunk) + len(data) > CHUNK_LIMIT:
                    raise UploadError('chunk_too_large', 413)
                chunk.extend(data)
            value, status = await run_in_threadpool(_assemble, cfg[0], *params, chunk)
        except UploadError as error:
            return response(error.payload, error.status)
        if status == 201:
            await run_in_threadpool(accounts.audit, request.state.user['username'],
                                    'cnki_inbox_upload', value['lane'], value['filename'])
        return response(value, status)

    return [Route('/api/admin/cnki/overview', overview), Route('/api/admin/cnki/shards', shards),
            Route('/api/admin/cnki/inbox/upload', upload, methods=['POST']),
            Route('/api/admin/cnki/fulltext/overview', fulltext_overview),
            Route('/api/admin/cnki/fulltext/ensure', fulltext_ensure, methods=['POST'])]

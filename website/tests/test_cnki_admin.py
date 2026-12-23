import ast
import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from test_web import signin

from siftra.config import Config
from siftra.web import cnki_admin
from siftra.web.app import create_app

BASE = '/api/admin/cnki'
UPLOAD = BASE + '/inbox/upload'


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


@pytest.fixture(autouse=True)
def clear_configuration(monkeypatch):
    monkeypatch.delenv('SIFTRA_CNKI_ADMIN_CONFIG', raising=False)
    monkeypatch.delenv('SIFTRA_CNKI_READER_CONFIG', raising=False)
    monkeypatch.setattr(
        cnki_admin,
        '_systemd_show',
        lambda unit, **_kw: {'LoadState': 'not-found', 'ActiveState': 'inactive', 'SubState': 'dead'},
    )


@pytest.fixture
def configured(tmp_path, monkeypatch):
    inbox, state, raw = (tmp_path / name for name in ('inbox', 'ingest-state', 'raw'))
    config = tmp_path / 'cnki-config.json'
    write_json(config, {'inbox_dir': str(inbox), 'state_dir': str(state), 'raw_root': str(raw)})
    monkeypatch.setenv('SIFTRA_CNKI_ADMIN_CONFIG', str(config))
    return inbox, state, raw, config


@pytest.fixture
def website(tmp_path, monkeypatch):
    monkeypatch.setenv('SIFTRA_WEB_STATE', str(tmp_path / 'web'))
    return Config(tmp_path, tmp_path / 'runtime', {})


@pytest.fixture
def admin(website):
    app = create_app(website, 'admin')
    accounts = app.state.accounts
    accounts.create('fixture_admin', 'fixture-admin-password', 'admin')
    accounts.reset('fixture_admin', 'fixture-admin-password', must_change=False)
    with TestClient(app, base_url='http://localhost:18089') as client:
        session, headers = signin(client, 'fixture_admin', 'fixture-admin-password')
        assert session.status_code == 200
        yield client, headers


def post_chunk(admin, filename='batch.xml', data=b'abc', *, upload_id='a' * 32, index=0, total=1):
    client, headers = admin
    return client.post(UPLOAD, content=data, headers={**headers, 'Content-Type': 'application/octet-stream'},
                       params={'filename': filename, 'upload_id': upload_id, 'chunk_index': index,
                               'total_chunks': total})


def test_reader_does_not_expose_routes(website):
    app = create_app(website, 'reader')
    assert all(not getattr(route, 'path', '').startswith(BASE) for route in app.routes)
    with TestClient(app, base_url='http://localhost:18088') as client:
        assert client.get(BASE + '/overview').status_code == 404
        assert client.get(BASE + '/shards').status_code == 404
        assert client.post(UPLOAD).status_code == 404


def test_management_guard(admin, website):
    client, headers = admin
    with TestClient(create_app(website, 'admin'), base_url='http://localhost:18089') as anonymous:
        assert anonymous.get(BASE + '/overview').status_code == 401
        assert anonymous.post(UPLOAD, headers={'Origin': headers['Origin']}).status_code == 401
    assert client.get(BASE + '/shards', headers={'Host': 'example.invalid'}).status_code == 400
    result = client.post(UPLOAD, headers={**headers, 'Origin': 'http://example.invalid'})
    assert (result.status_code, result.json()['error']) == (403, 'origin_rejected')
    result = client.post(UPLOAD, headers={**headers, 'X-CSRF-Token': 'wrong'})
    assert (result.status_code, result.json()['error']) == (403, 'csrf_rejected')
    with client.app.state.accounts.db() as db:
        db.execute("UPDATE users SET role='reader' WHERE username='fixture_admin'")
    result = client.get(BASE + '/overview')
    assert (result.status_code, result.json()['error']) == (403, 'administrator_required')


@pytest.mark.parametrize('mode', ['unset', 'missing', 'invalid', 'missing_inbox'])
def test_unconfigured(admin, mode, tmp_path, monkeypatch):
    client, _ = admin
    config = tmp_path / 'config.json'
    if mode != 'unset':
        monkeypatch.setenv('SIFTRA_CNKI_ADMIN_CONFIG', str(config))
    if mode == 'invalid':
        config.write_text('{ invalid', encoding='utf-8')
    if mode == 'missing_inbox':
        write_json(config, {'state_dir': str(tmp_path / 'state')})
    result = client.get(BASE + '/overview')
    assert result.status_code == 200
    assert result.json()['enabled'] is False
    assert result.json()['reason'] == 'inbox_dir_not_configured'
    result = client.get(BASE + '/shards')
    assert result.status_code == 200
    assert {key: result.json()[key] for key in ('enabled', 'items', 'total')} == {
        'enabled': False, 'items': [], 'total': 0,
    }
    result = post_chunk(admin)
    assert result.status_code == 503
    assert result.json()['error'] == 'cnki_admin_not_configured'
    assert result.json()['message'] == '知网管理投递目录尚未配置。'


@pytest.fixture
def shard_catalog(configured):
    _, _, raw, _ = configured
    entries = [
        ('CMFD/CLC/TN49/2025', 'pending', 0, None, []),
        ('CDFD/CLC/TN43/2025', 'partial', 500, 1400, ['501-1100', '1300-1400']),
        ('CDFD/CLC/TN40/2025', 'pending', 5, None, []),
        ('CDFD/CLC/TN30/2026', 'source_no_data', 0, 0, []),
        ('CDFD/CLC/TN38/2025', 'empty_confirmed', 0, 0, []),
        ('CMFD/CLC/TN72/2026', 'complete', 12, 12, []),
        ('CDFD/UNIT/example/2025', 'split', 0, 6500, ['1-6500']),
        ('CPFD/TOPIC/example/0000', 'pending', 0, None, []),
    ]
    write_json(raw / 'catalogInfo' / 'shards.json', {'schema_version': 1, 'shards': {
        shard: {'shard_id': shard, 'db_code': shard.split('/')[0], 'scope_type': shard.split('/')[1],
                'scope_key': shard.split('/')[2], 'year': int(shard.split('/')[3]), 'status': status,
                'collected_unique': count, 'expected_total': total, 'missing_item_ranges': ranges,
                'query_desc': 'SU=analog', 'updated_at': '2026-11-18T03:00:00Z',
                'path': str(raw / 'articleInfo' / (shard + '.json'))}
        for shard, status, count, total, ranges in entries
    }})


def test_overview_reads_worker_files_and_filters_private_fields(admin, configured, shard_catalog):
    client, _ = admin
    inbox, state, raw, _ = configured
    recent_jobs = [
        {'kind': 'export', 'filename': str(inbox / 'batch.xml'), 'status': 'done', 'duration_ms': 13,
         'records': 7, 'shards': ['CDFD/CLC/TN30/2026', str(raw / 'private')], 'source': str(inbox)}
    ] * 21
    write_json(state / 'ingest-heartbeat.json', {
        'service': 'siftra-cnki-ingest.service', 'status': 'active', 'updated_at': '2026-11-18T03:00:00Z',
        'heartbeat_epoch': 1, 'inbox': {'exports_pending': 3, 'processing_count': 2, 'path': str(state)},
        'totals': {'exports_processed': 9, 'records_ingested': 31, 'path': str(raw)},
        'backpressure': {'active': False, 'last_error': f'Cannot open {raw / "file with spaces"}'},
        'circuit_breaker': {'state': 'closed'}, 'recent_jobs': recent_jobs,
    })
    quarantine = inbox / 'quarantine'
    write_json(quarantine / 'failed.xml.error.json', {
        'filename': str(inbox / 'failed.xml'), 'kind': 'export', 'error_code': 'invalid_xml',
        'diagnostic': f'Cannot open {inbox / "file with spaces"}',
        'quarantined_at': '2026-11-18T03:00:00Z', 'sha256': 'f' * 64, 'path': str(inbox),
    })
    write_json(quarantine / 'too-big.error.json', {'diagnostic': 'a' * (64 * 1024)})
    (quarantine / 'symlink.error.json').symlink_to(quarantine / 'failed.xml.error.json')
    result = client.get(BASE + '/overview')
    assert result.status_code == 200
    value = result.json()
    assert value['enabled']
    assert value['heartbeat']['status'] == 'active'
    assert value['heartbeat']['inbox']['exports_pending'] == 3
    assert value['heartbeat']['totals']['records_ingested'] == 31
    assert value['heartbeat']['circuit_breaker'] == {'state': 'closed'}
    assert len(value['recent_jobs']) == 20
    assert value['recent_jobs'][0]['filename'] == 'batch.xml'
    assert value['recent_jobs'][0]['shards'][0] == 'CDFD/CLC/TN30/2026'
    assert 'source' not in value['recent_jobs'][0]
    assert [row['filename'] for row in value['quarantine_errors']] == ['failed.xml']
    assert value['quarantine_errors'][0]['error_code'] == 'invalid_xml'
    assert 'path' not in value['quarantine_errors'][0]
    assert all(str(path) not in result.text for path in (inbox, state, raw))
    summary = value['shards_summary']
    assert summary['total'] == 8
    assert summary['status_counts'] == {'complete': 1, 'partial': 1, 'empty_confirmed': 2, 'pending': 3, 'split': 1}
    groups = {row['group']: row for row in summary['by_group']}
    assert groups['TN4'] == {'group': 'TN4', 'total': 3, 'complete': 0, 'partial': 1,
                             'empty_confirmed': 0, 'pending': 2, 'collected_unique': 505, 'expected_total': 1400}
    assert groups['TN3']['empty_confirmed'] == 2
    assert groups['TN7']['complete'] == 1
    assert groups['OTHER']['total'] == 2
    assert [row['year'] for row in summary['by_year']] == [2026, 2025, 0]


def test_offline_counts_and_dynamic_reader_config_fallback(admin, configured, monkeypatch):
    client, _ = admin
    inbox, _, _, config = configured
    monkeypatch.delenv('SIFTRA_CNKI_ADMIN_CONFIG')
    monkeypatch.setenv('SIFTRA_CNKI_READER_CONFIG', str(config))
    write_json(config, {'inbox_dir': str(inbox)})
    for name in ('exports/batch.xml', 'exports/batch.xml.ready', 'exports/.hidden', 'exports/chunk.part',
                 'exports/incomplete.tmp', 'exports/browser.crdownload', 'exports/inbox.lock',
                 'files/paper.pdf', 'processing/files/pending.pdf', 'processing/exports/pending.xml',
                 'processing/exports/pending.xml.receipt.json', 'quarantine/invalid.xml',
                 'quarantine/invalid.xml.error.json'):
        path = inbox / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (inbox / 'exports' / 'unsafe.xml').symlink_to(inbox / 'exports' / 'batch.xml')
    result = client.get(BASE + '/overview').json()
    assert result['heartbeat']['status'] == 'offline'
    assert result['heartbeat']['heartbeat_epoch'] is None
    assert result['heartbeat']['inbox'] == {'exports_pending': 1, 'files_pending': 1, 'processing_count': 2,
                                            'processed_today': 0, 'quarantined_count': 1}
    assert result['recent_jobs'] == []
    assert result['shards_summary']['total'] == 0
    write_json(inbox.parent / 'state' / 'ingest-heartbeat.json', {'status': 'backoff'})
    assert client.get(BASE + '/overview').json()['heartbeat']['status'] == 'backoff'


@pytest.mark.parametrize('content', [None, b'{', b'[]', b'{}', b'{"padding":"' + b'x' * (64 * 1024) + b'"}'],
                         ids=['missing', 'invalid', 'non-object', 'empty', 'oversized'])
def test_overview_defaults_when_coordinator_snapshot_is_unavailable(admin, configured, content):
    client, _ = admin
    _, state, _, _ = configured
    snapshot = state / 'coordinator-status.json'
    if content is not None:
        state.mkdir()
        snapshot.write_bytes(content)
    result = client.get(BASE + '/overview')
    assert result.status_code == 200
    assert result.json()['coordinator'] == {
        'configured': False, 'service': 'siftra-cnki-coordinator.service', 'status': 'offline',
        'paused': False, 'updated_at': None, 'heartbeat_epoch': None, 'leases_active': 0,
        'totals': {'batches_received': 0, 'records_received': 0, 'empty_shards_confirmed': 0,
                   'split_shards_reported': 0, 'challenge_pauses': 0},
        'nodes': [], 'fulltext': dict.fromkeys(cnki_admin.cnki_acquisition.COUNT_FIELDS, 0),
    }
    assert result.json()['heartbeat']['service'] == 'siftra-cnki-ingest.service'
    if content is None:
        assert not state.exists()


def test_overview_reads_current_three_node_coordinator_snapshot(admin, configured):
    client, _ = admin
    _, state, _, _ = configured
    snapshot = state / 'coordinator-status.json'
    totals = {'batches_received': 18, 'records_received': 4120, 'empty_shards_confirmed': 9,
              'split_shards_reported': 1, 'challenge_pauses': 1}
    value = {
        'service': 'siftra-cnki-coordinator.service', 'status': 'active', 'paused': False,
        'updated_at': '2026-11-28T08:20:00Z', 'heartbeat_epoch': 1795854000.0,
        'leases_active': 2, 'totals': totals,
        'fulltext': {**dict.fromkeys(cnki_admin.cnki_acquisition.COUNT_FIELDS, 0), 'queued': 2, 'ready_total': 3},
        'nodes': [
            {'node_id': 'fixture-campus', 'label': 'Campus network', 'state': 'working',
             'route_mode': 'direct_campus', 'route_verified': True, 'active_shard': 'CDFD/CLC/TN43/2025',
             'active_task_kind': 'fulltext_p0', 'fulltext_downloaded': 3, 'fulltext_failed': 1,
             'last_seen_at': '2026-11-28T08:19:58Z', 'last_seen_epoch': 1795853998.0,
             'batches_uploaded': 8, 'records_exported': 1840, 'empty_confirmed': 4,
             'challenge_reason': None, 'takeover_available': False},
            {'node_id': 'fixture-mac', 'state': 'idle', 'route_verified': True,
             'batches_uploaded': 6, 'records_exported': 1480, 'empty_confirmed': 3},
            {'node_id': 'fixture-desktop', 'state': 'challenge_paused', 'route_mode': 'socks5_vpn_guard',
             'batches_uploaded': 4, 'records_exported': 800, 'empty_confirmed': 2,
             'challenge_reason': 'url:/verify', 'takeover_available': True},
        ],
    }
    write_json(snapshot, value)
    original = snapshot.read_bytes(), snapshot.stat().st_mtime_ns
    result = client.get(BASE + '/overview')
    assert result.status_code == 200
    coordinator = result.json()['coordinator']
    assert coordinator == {**value, 'configured': True, 'nodes': coordinator['nodes']}
    campus, macmini, desktop = coordinator['nodes']
    assert campus == value['nodes'][0]
    assert macmini['node_id'] == macmini['label'] == 'fixture-mac'
    assert macmini['state'] == 'idle' and macmini['active_task_kind'] is None
    assert all(desktop[key] == expected for key, expected in value['nodes'][2].items())
    assert (snapshot.read_bytes(), snapshot.stat().st_mtime_ns) == original

    value['nodes'][2].update(state='route_blocked', takeover_available=False)
    write_json(snapshot, value)
    desktop = client.get(BASE + '/overview').json()['coordinator']['nodes'][2]
    assert desktop['state'] == 'route_blocked'
    assert desktop['takeover_available'] is False


def test_overview_filters_private_coordinator_data(admin, configured):
    client, _ = admin
    _, state, raw, _ = configured
    path = str(raw / 'private' / 'state.json')
    url = 'https://snapshot.example.invalid/verify?value=synthetic-query'
    proxy = 'socks5h://snapshot.example.invalid:1080'
    address = '192.0.2.10'
    ipv6 = '2001:db8::10'
    login = 'fixture-user@snapshot.example.invalid'
    hint = f'ssh -L 9443:{address}:443 {login}'
    write_json(state / 'coordinator-status.json', {
        'service': f'token=synthetic-service-token {url}',
        'status': 'Bearer synthetic-bearer-token',
        'updated_at': f'connection from {ipv6}',
        'heartbeat_epoch': float('nan'),
        'totals': {'batches_received': True, 'records_received': -1, 'private_value': path},
        'nodes': [
            {'node_id': address},
            {'node_id': 'fixture-node', 'label': f'node at {address}:9443',
             'state': 'unrecognized', 'route_mode': f'proxy {proxy} {login}', 'route_verified': 'true',
             'active_shard': f'CDFD/UNIT/{address}/2025', 'last_seen_at': path,
             'last_seen_epoch': True, 'challenge_reason': 'cookie=synthetic-cookie',
             'takeover_available': 1, 'takeover_hint': hint},
            {'node_id': 'fixture-backup', 'challenge_reason': hint},
        ],
    })
    result = client.get(BASE + '/overview')
    assert result.status_code == 200
    for private in (address, ipv6, path, url, proxy, login, 'snapshot.example.invalid', 'synthetic-query',
                    'synthetic-service-token', 'synthetic-bearer-token', 'synthetic-cookie', 'ssh -L',
                    'takeover_hint', 'private_value'):
        assert private not in result.text
    coordinator = result.json()['coordinator']
    assert coordinator['service'] == '[已隐藏] [已隐藏]'
    assert coordinator['heartbeat_epoch'] is None
    assert not any(coordinator['totals'].values())
    node, backup = coordinator['nodes']
    assert node['label'] == 'node at [地址已隐藏]'
    assert node['state'] == 'offline'
    assert node['active_shard'] is None
    assert node['last_seen_at'] == '[路径已隐藏]'
    assert node['last_seen_epoch'] is None
    assert node['route_verified'] is False
    assert node['takeover_available'] is False
    assert backup['challenge_reason'] == '[已隐藏]'


def test_shard_filters_pagination_and_hints(admin, shard_catalog):
    client, _ = admin
    path = BASE + '/shards'
    filters = {'scope': 'tn4', 'db_code': 'CDFD', 'status': 'incomplete', 'year': '2025', 'limit': 1}
    first = client.get(path, params=filters).json()
    assert first['total'] == 2 and first['limit'] == 1 and first['offset'] == 0
    assert first['items'][0]['next_range_hint'] == '6-505'
    assert first['items'][0]['suggested_filename_prefix'] == 'CDFD_TN40_2025_6-505_of_TOTAL.xml'
    result = client.get(path, params={**filters, 'offset': 1}).json()
    item, = result['items']
    assert item['shard_id'] == 'CDFD/CLC/TN43/2025'
    assert item['db_filter_hint'] == '博士论文库 (CDFD)'
    assert item['kns_query_hint'] == "CLC='TN43*' AND YE=2025"
    assert item['group'] == 'TN4'
    assert item['next_range_hint'] == '501-1000'
    assert item['missing_item_ranges'] == ['501-1100', '1300-1400']
    assert 'path' not in item
    # Read the maintenance contract without importing its separate package.
    repo_root = Path(__file__).resolve().parents[2]
    source = repo_root / 'src/siftra/cnki/shards.py'
    if not source.is_file():
        source = repo_root / 'src/cirdc/cnki/shards.py'
    contract = next(node.value for node in ast.parse(source.read_text()).body
                    if isinstance(node, ast.Assign) and node.targets[0].id == 'PRECISE_BATCH_RE')
    pattern = ast.literal_eval(contract.args[0])
    assert re.fullmatch(pattern, item['suggested_filename_prefix'], re.IGNORECASE)

    empty = client.get(path, params={'status': 'empty_confirmed'}).json()['items']
    assert len(empty) == 2
    assert all(row['status'] == 'empty_confirmed' and not row['next_range_hint'] for row in empty)
    assert client.get(path, params={'status': 'source_no_data'}).json()['total'] == 1
    unit, = client.get(path, params={'status': 'split'}).json()['items']
    assert unit['kns_query_hint'] == "DU='example' AND YE=2025"
    assert unit['suggested_filename_prefix'] == 'CDFD_UNIT_example_2025_1-500_of_6500.xml'
    undated, = client.get(path, params={'year': 0}).json()['items']
    assert undated['kns_query_hint'] == 'SU=analog AND YE=0'


@pytest.mark.parametrize('params', [
    {'scope': 'a' * 65}, {'scope': '../TN4'}, {'db_code': 'bad'}, {'status': 'unknown'},
    {'year': '202'}, {'year': '1977'}, {'year': '2101'}, {'year': '-1'},
    {'limit': '0'}, {'limit': '1001'}, {'limit': '1.5'}, {'offset': '-1'},
])
def test_invalid_filters_return_422(admin, configured, params):
    assert admin[0].get(BASE + '/shards', params=params).status_code == 422


def test_multichunk_export_is_published_and_audited(admin, configured):
    inbox, _, _, _ = configured
    name = 'CDFD_TN43_2025_1-2_of_2.xml'
    first, last = b'x' * (256 * 1024), b'<last/>'
    result = post_chunk(admin, name, first, total=2)
    assert result.status_code == 202
    assert result.json()['bytes_received'] == len(first)
    assert not list((inbox / 'exports').iterdir())
    assert (inbox / ('.' + 'a' * 32 + '.uploading.part')).read_bytes() == first
    result = post_chunk(admin, name, last, index=1, total=2)
    assert result.status_code == 201
    receipt = result.json()
    assert receipt['filename'] == name and receipt['lane'] == 'exports' and receipt['ready_marker']
    assert receipt['bytes'] == len(first + last)
    assert receipt['sha256'] == hashlib.sha256(first + last).hexdigest()
    assert (inbox / 'exports' / name).read_bytes() == first + last
    assert (inbox / 'exports' / (name + '.ready')).stat().st_size == 0
    assert not list(inbox.glob('.*.upload*'))
    event = next(value for value in admin[0].app.state.accounts.events() if value['action'] == 'cnki_inbox_upload')
    assert event['target'] == 'exports' and event['detail'] == name


@pytest.mark.parametrize('extension', ['caj', 'nh', 'kdh', 'PDF'])
def test_fulltext_lanes(admin, configured, extension):
    inbox, _, _, _ = configured
    filename = f'论文.{extension}'
    result = post_chunk(admin, filename, b'payload')
    assert result.status_code == 201
    assert result.json()['lane'] == 'files'
    assert (inbox / 'files' / filename).read_bytes() == b'payload'
    assert (inbox / 'files' / (filename + '.ready')).stat().st_size == 0


@pytest.mark.parametrize('extension', ['exe', 'sh', 'zip', 'py', ''])
def test_rejects_unsupported_extension(admin, configured, extension):
    result = post_chunk(admin, 'blocked' + ('.' + extension if extension else ''))
    assert (result.status_code, result.json()['error']) == (422, 'unsupported_file_extension')


def test_filenames_strip_paths_and_controls_and_stay_within_byte_limit(admin, configured):
    inbox, _, _, _ = configured
    result = post_chunk(admin, '../../..evil.xml')
    assert result.status_code == 201 and result.json()['filename'] == 'evil.xml'
    assert not (inbox / 'evil.xml').exists()
    result = post_chunk(admin, '..\\tmp\\.论\u202e\x7f文.xml')
    assert result.status_code == 201 and result.json()['filename'] == '论文.xml'
    name = '长' * 300 + '.xml'
    for counter in range(3):
        result = post_chunk(admin, name, b'new', upload_id=f'{counter:032x}')
        assert result.status_code == 201
        path = inbox / 'exports' / (result.json()['filename'] + '.ready')
        limit = min(240, os.pathconf(path.parent, 'PC_NAME_MAX') - 24)
        assert path.is_file() and len(path.name.encode()) <= limit
    assert post_chunk(admin, '../../..').json()['error'] == 'invalid_filename'


def test_concurrent_same_filename_and_dangling_ready_marker(admin, configured):
    inbox, _, _, _ = configured
    lane = inbox / 'exports'
    lane.mkdir(parents=True)
    (lane / 'batch.xml.ready').touch()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda counter: post_chunk(admin, data=b'same', upload_id=f'{counter:032x}'), range(4)))
    names = {result.json()['filename'] for result in results}
    assert all(result.status_code == 201 for result in results)
    hashed = 'batch_' + hashlib.sha256(b'same').hexdigest()[:8]
    assert names == {hashed + suffix + '.xml' for suffix in ('', '_2', '_3', '_4')}
    assert not (lane / 'batch.xml').exists()
    assert all((lane / name).read_bytes() == b'same' and (lane / (name + '.ready')).exists() for name in names)
    assert not list(inbox.glob('.*.upload*'))


def test_upload_order_identity_headers_and_empty_file(admin, configured):
    inbox, _, _, _ = configured
    result = post_chunk(admin, index=1, total=2)
    assert (result.status_code, result.json()['error']) == (409, 'chunk_out_of_order')
    assert post_chunk(admin, total=2).status_code == 202
    assert post_chunk(admin, 'different.xml', index=1, total=2).status_code == 409
    client, headers = admin
    result = client.post(UPLOAD, content=b'def', headers={
        **headers, 'X-Upload-Filename': 'batch.xml', 'X-Upload-Id': 'a' * 32,
        'X-Chunk-Index': '1', 'X-Total-Chunks': '2',
    })
    assert result.status_code == 201
    assert (inbox / 'exports' / 'batch.xml').read_bytes() == b'abcdef'
    header_pairs = [(key.encode(), value.encode()) for key, value in headers.items()]
    result = client.post(UPLOAD, content=b'utf8', headers=[
        *header_pairs, (b'X-Upload-Filename', '题录.xml'.encode()),
        (b'X-Upload-Id', b'b' * 32), (b'X-Chunk-Index', b'0'), (b'X-Total-Chunks', b'1'),
    ])
    assert result.status_code == 201 and result.json()['filename'] == '题录.xml'
    assert (inbox / 'exports' / '题录.xml').read_bytes() == b'utf8'
    result = post_chunk(admin, data=b'')
    assert (result.status_code, result.json()['error']) == (422, 'empty_file')
    assert not list(inbox.glob('.*.upload*'))
    assert post_chunk(admin, upload_id='bad').json()['error'] == 'invalid_upload_id'
    assert post_chunk(admin, total=65).json()['error'] == 'invalid_chunk_params'


def test_chunk_and_file_limits_leave_no_partial_publication(admin, configured, monkeypatch):
    inbox, _, _, _ = configured
    result = post_chunk(admin, data=(b'x' * (1024 * 1024) for _ in range(9)))
    assert (result.status_code, result.json()['error']) == (413, 'chunk_too_large')
    monkeypatch.setattr(cnki_admin, 'FILE_LIMIT', 5)
    assert post_chunk(admin, total=2).status_code == 202
    result = post_chunk(admin, index=1, total=2)
    assert (result.status_code, result.json()['error']) == (413, 'file_too_large')
    assert not list(inbox.glob('.*.upload*'))
    assert not list((inbox / 'exports').iterdir())


def test_retry_after_unjournaled_write_truncates_to_confirmed_size(admin, configured):
    inbox, _, _, _ = configured
    assert post_chunk(admin, total=2).status_code == 202
    path = inbox / ('.' + 'a' * 32 + '.uploading.part')
    with path.open('ab') as stream:
        stream.write(b'uncommitted')
    result = post_chunk(admin, data=b'def', index=1, total=2)
    assert result.status_code == 201
    assert (inbox / 'exports' / 'batch.xml').read_bytes() == b'abcdef'


@pytest.mark.parametrize('suffix', ['xls', 'xlsx'])
def test_excel_exports_are_accepted_into_the_exports_lane(admin, configured, suffix):
    inbox, *_ = configured
    filename = 'batch.' + suffix
    response = post_chunk(admin, filename, data=b'workbook')
    assert response.status_code == 201
    assert (inbox / 'exports' / filename).read_bytes() == b'workbook'


def test_cnki_service_names_and_legacy_systemd_fallback(admin, configured, monkeypatch):
    from types import SimpleNamespace

    assert cnki_admin.SERVICE == 'siftra-cnki-ingest.service'
    assert cnki_admin.LEGACY_SERVICE == 'cirdc-cnki-ingest.service'
    assert cnki_admin.COORDINATOR_SERVICE == 'siftra-cnki-coordinator.service'
    assert cnki_admin.LEGACY_COORDINATOR_SERVICE == 'cirdc-cnki-coordinator.service'

    client, _ = admin
    _, state, _, _ = configured

    # Without snapshots, overview probes systemd and falls back to legacy cirdc-cnki-*.service when primary is not-found.
    def _legacy_active_show(unit, **_kw):
        if unit in ('cirdc-cnki-ingest.service', 'cirdc-cnki-coordinator.service'):
            return {'LoadState': 'loaded', 'ActiveState': 'active', 'SubState': 'running'}
        return {'LoadState': 'not-found', 'ActiveState': 'inactive', 'SubState': 'dead'}

    monkeypatch.setattr(cnki_admin, '_systemd_show', _legacy_active_show)
    probed_overview = client.get(BASE + '/overview').json()
    assert probed_overview['heartbeat']['service'] == 'cirdc-cnki-ingest.service'
    assert probed_overview['heartbeat']['status'] == 'active'
    assert probed_overview['coordinator']['service'] == 'cirdc-cnki-coordinator.service'
    assert probed_overview['coordinator']['status'] == 'active'

    # Legacy snapshots from pre-rename units remain visible without blanking the admin view.
    write_json(state / 'ingest-heartbeat.json', {'service': 'cirdc-cnki-ingest.service', 'status': 'active'})
    write_json(state / 'coordinator-status.json', {'service': 'cirdc-cnki-coordinator.service', 'status': 'active'})
    overview = client.get(BASE + '/overview').json()
    assert overview['heartbeat']['service'] == 'cirdc-cnki-ingest.service'
    assert overview['coordinator']['service'] == 'cirdc-cnki-coordinator.service'

    # Restore real _systemd_show to test runner behavior directly.
    monkeypatch.undo()

    calls = []

    def fake_runner(units):
        def _run(cmd, **kwargs):
            unit = cmd[3] if '--user' in cmd else cmd[2]
            calls.append(unit)
            stdout = units.get(unit, 'LoadState=not-found\nActiveState=inactive\nSubState=dead\n')
            return SimpleNamespace(returncode=0, stdout=stdout)
        return _run

    fallback = cnki_admin.query_service_status(
        cnki_admin.SERVICE, cnki_admin.LEGACY_SERVICE,
        runner=fake_runner({'cirdc-cnki-ingest.service': 'LoadState=loaded\nActiveState=active\nSubState=running\n'}),
    )
    assert fallback == {
        'service': 'cirdc-cnki-ingest.service', 'load_state': 'loaded',
        'active_state': 'active', 'sub_state': 'running', 'status': 'active',
    }
    assert calls == ['siftra-cnki-ingest.service', 'cirdc-cnki-ingest.service']

    # When systemctl fails (timeout/dbus error -> rc != 0), do NOT fall back to legacy or report not-found.
    calls.clear()
    err_probe = cnki_admin.query_service_status(
        cnki_admin.SERVICE, cnki_admin.LEGACY_SERVICE,
        runner=lambda cmd, **kw: (calls.append(cmd[3]), SimpleNamespace(returncode=1, stdout=''))[1],
    )
    assert err_probe['service'] == 'siftra-cnki-ingest.service'
    assert err_probe['load_state'] == 'unknown'
    assert calls == ['siftra-cnki-ingest.service']

    # When primary siftra-cnki-coordinator.service is loaded, it wins without querying legacy.
    calls.clear()
    primary = cnki_admin.query_service_status(
        cnki_admin.COORDINATOR_SERVICE, cnki_admin.LEGACY_COORDINATOR_SERVICE,
        runner=fake_runner({
            'siftra-cnki-coordinator.service': 'LoadState=loaded\nActiveState=active\nSubState=running\n',
            'cirdc-cnki-coordinator.service': 'LoadState=loaded\nActiveState=active\nSubState=running\n',
        }),
    )
    assert primary['service'] == 'siftra-cnki-coordinator.service'
    assert primary['status'] == 'active'
    assert calls == ['siftra-cnki-coordinator.service']

    # When neither unit is loaded, report offline under the primary service name.
    absent = cnki_admin.query_service_status(
        cnki_admin.COORDINATOR_SERVICE, cnki_admin.LEGACY_COORDINATOR_SERVICE,
        runner=fake_runner({}),
    )
    assert absent['service'] == 'siftra-cnki-coordinator.service'
    assert absent['status'] == 'offline'

"""Exercise the website boundary against a disposable Contract A HTTP server."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from siftra.config import Config
from siftra.web import cnki, cnki_acquisition as acquisition
from siftra.web.app import create_app
from test_cnki_admin import admin as admin  # noqa: PLC0414
from test_cnki_admin import website as website  # noqa: PLC0414
from test_cnki_reader import cnki_catalog as cnki_catalog  # noqa: PLC0414
from test_cnki_resources_web import reading as reading  # noqa: PLC0414


READER = '/api/cnki'
AGENT = '/api/agent/v1/cnki'
ORIGIN = {'Origin': 'http://testserver'}
TOKEN = 'fixture-only-token'


@pytest.fixture
def coordinator(monkeypatch):
    state = SimpleNamespace(calls=[], response_status=200, state='queued',
                            error=None, request_id='req_123-CNKI')
    token_header = 'X-CNKI-Internal-Token'

    class Handler(BaseHTTPRequestHandler):
        def handle_request(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            state.calls.append((self.command, self.path, json.loads(raw) if raw else None,
                                self.headers.get(token_header)))
            if self.path.endswith('/overview'):
                body = {'counts': {'queued': 3, 'ready_total': 2, 'failed': -1, 'private_count': 77},
                        'items': [{'state': 'failed', 'paper_id': 1, 'request_id': state.request_id,
                                   'error': state.error, 'title': 'Example title', 'worker_pid': 100}]}
            else:
                body = {'schema_version': 1, 'request_id': state.request_id, 'paper_id': 1,
                        'state': state.state, 'queue_position': 2, 'retry_after': 3,
                        'error': state.error, 'updated_at': '2026-11-29T08:00:00Z',
                        'status_url': 'https://example.invalid/private', 'private': TOKEN}
            self.send_response(state.response_status)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        do_GET = do_POST = handle_request

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        state.url = f'http://127.0.0.1:{server.server_port}'
        monkeypatch.setenv('HTTP_PROXY', 'http://example.invalid:1')
        monkeypatch.setenv('NO_PROXY', '')
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
        thread.start()
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def reader(cnki_catalog, tmp_path, monkeypatch):
    for name in ('SIFTRA_CNKI_COORDINATOR_URL', 'SIFTRA_CNKI_INTERNAL_TOKEN', 'SIFTRA_CNKI_ADMIN_CONFIG'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('SIFTRA_WEB_STATE', str(tmp_path / 'web'))
    monkeypatch.setenv('SIFTRA_CNKI_READER_CONFIG', 'fixture-profile')
    monkeypatch.setattr(cnki, 'Catalog', lambda _: cnki_catalog)
    from siftra.web import app
    monkeypatch.setattr(app.SearchRateLimiter, 'allow', lambda *_: False)
    with TestClient(create_app(Config(tmp_path, tmp_path / 'runtime', {}), reader_auth='public')) as client:
        yield client


def configure(catalog, coordinator):
    catalog.config['coordinator'] = {'url': coordinator.url, 'internal_token': TOKEN}


def test_ensure_is_public_and_unthrottled_and_forwards_catalog_metadata(reader, cnki_catalog, coordinator):
    configure(cnki_catalog, coordinator)
    assert reader.get(READER + '/papers').status_code == 429
    for _ in range(12):
        result = reader.post(READER + '/papers/1/resources/ensure', headers=ORIGIN)
        assert result.status_code == 202
        assert result.headers['Retry-After'] == '3'
        assert result.json()['status_url'] == READER + '/requests/req_123-CNKI'
    result = reader.post(READER + '/papers/1/ensure', headers=ORIGIN, json={'retry': True})
    assert result.status_code == 202
    method, path, payload, token = coordinator.calls[-1]
    assert (method, path, token) == ('POST', '/v1/cnki/fulltext/ensure', TOKEN)
    paper = cnki_catalog.paper(paper_id=1)
    assert payload == {'paper_id': 1, **{key: paper[key] for key in
                       ('cnki_id', 'db_code', 'title', 'author', 'institution', 'doi', 'cnki_url')},
                       'kns_filename': paper['kns_filename'] or paper['filename'], 'origin': 'reader', 'retry': True}

    value = reader.post(AGENT + '/papers/1/ensure', json={'retry': False})
    assert value.status_code == 202 and value.json()['status_url'] == AGENT + '/requests/req_123-CNKI'
    assert coordinator.calls[-1][2]['origin'] == 'agent'
    for prefix in (READER, AGENT):
        coordinator.state = 'ready'
        value = reader.get(prefix + '/requests/req_123-CNKI')
        assert value.status_code == 200 and value.json()['state'] == 'ready'
        assert value.json()['status_url'] == prefix + '/requests/req_123-CNKI'
    coordinator.state = 'unsupported_drm'
    assert reader.post(AGENT + '/papers/1/ensure').status_code == 200
    assert reader.get('/api/agent/v1/capabilities').json()['sources']['cnki'] == {
        'enabled': True, 'api_base': AGENT, 'ensure': True, 'read_only': False,
    }


def test_invalid_inputs_and_local_pdf_short_circuit(reader, reading, coordinator):
    catalog, _, _, _ = reading
    configure(catalog, coordinator)
    assert reader.post(READER + '/papers/999/ensure', headers=ORIGIN).status_code == 404
    for body in ('[]', 'null', '{', '{"retry":1}', '{"retry":"false"}'):
        assert reader.post(READER + '/papers/1/ensure', headers=ORIGIN, content=body).status_code == 422
    assert reader.get(READER + '/requests/bad.id').status_code == 422
    assert reader.get(AGENT + '/requests/' + 'a' * 129).status_code == 422
    assert reader.post(READER + '/papers/1/ensure', headers=ORIGIN, content=' ' * 1025).status_code == 413
    assert reader.post(READER + '/papers/1/ensure', headers={'Origin': 'https://example.invalid'}).status_code == 403
    result = reader.post(READER + '/papers/1/ensure', headers=ORIGIN)
    assert result.status_code == 200
    assert result.json()['request_id'] is None
    assert result.json()['resources']['resources']['pdf']['state'] == 'ready'
    assert not coordinator.calls
    assert reader.post(READER + '/papers/1/ensure', headers=ORIGIN, json={'retry': True}).status_code == 202
    assert coordinator.calls[-1][2]['retry'] is True


def test_detail_and_resources_degrade_and_redact(reader, cnki_catalog, coordinator, tmp_path):
    result = reader.post(AGENT + '/papers/1/ensure')
    assert result.status_code == 503
    assert result.json()['error'] == 'cnki_acquisition_not_configured'
    endpoints = (READER + '/papers/1', READER + '/papers/1/resources')
    for endpoint in endpoints:
        value = reader.get(endpoint).json()
        assert value.get('paper', value)['acquisition']['state'] == 'not_configured'
    configure(cnki_catalog, coordinator)

    private = [str(tmp_path), '8.8.4.4', '2001:db8::', 'https://example.invalid/foo', TOKEN, 'other-secret']
    coordinator.error = 'fault ' + ' '.join(private[:-1]) + ' "Token": "' + private[-1] + '"\x00'
    for endpoint in endpoints:
        value = reader.get(endpoint).json()
        public = value.get('paper', value)['acquisition']
        assert public['state'] == 'queued'
        assert public['status_url'] == READER + '/requests/' + coordinator.request_id
        assert all(secret not in json.dumps(public) for secret in private)
        assert set(public) == {'schema_version', 'request_id', 'paper_id', 'state', 'queue_position',
                               'retry_after', 'retry_after_seconds', 'status_url', 'next_action', 'error', 'updated_at'}
    coordinator.response_status = 404
    assert reader.get(AGENT + '/requests/unknown').status_code == 404
    for status in (429, 503):
        coordinator.response_status = status
        result = reader.post(AGENT + '/papers/1/ensure')
        assert result.status_code == 503 and result.headers['Retry-After'] == '5'
        assert result.json()['error'] == 'cnki_coordinator_unavailable'
        assert all(reader.get(endpoint).status_code == 200 for endpoint in endpoints)

    count = len(coordinator.calls)
    cnki_catalog.search('LNA')
    assert len(coordinator.calls) == count


@pytest.mark.parametrize('url', [
    'https://localhost:18761', 'http://example.invalid:18761', 'http://localhost',
    'http://localhost:0', 'http://localhost:65536', 'http://localhost:abc',
    'http://user@localhost:18761', 'http://localhost:18761?', 'http://localhost:18761#',
    'http://local\thost:18761', 'http://localhost:18761' + '@127.0.0.1:18761',
])
def test_reject_non_loopback_or_ambiguous_coordinator_settings(url):
    assert not acquisition.is_configured({'coordinator_url': url})


def test_profile_env_fallback_and_connection_failure(coordinator, monkeypatch, tmp_path):
    assert acquisition.is_configured({'coordinator_url': 'http://[::1]:18761'})
    assert acquisition.is_configured({'coordinator_url': 'http://localhost:18761'})
    profile = tmp_path / 'reader.json'
    profile.write_text(json.dumps({'coordinator_url': coordinator.url,
                                    'coordinator_internal_token': TOKEN}))
    monkeypatch.setenv('SIFTRA_CNKI_ADMIN_CONFIG', str(tmp_path / 'absent'))
    monkeypatch.setenv('SIFTRA_CNKI_READER_CONFIG', str(profile))
    assert acquisition.is_configured(None) and acquisition.is_configured(profile)
    for config in (None, profile):
        assert acquisition.paper_status(config, 1)['state'] == 'queued'
    assert coordinator.calls[-1][-1] == TOKEN

    def disconnect(*args, **kwargs):
        raise ConnectionRefusedError('private fixture error')

    monkeypatch.setattr(acquisition.http.client.HTTPConnection, 'request', disconnect)
    value = acquisition.paper_status(None, 1)
    assert (value['state'], value['retry_after'], value['error']) == (
        'unavailable', 5, 'cnki_coordinator_unavailable')
    assert acquisition.overview(None) == {'configured': False, 'counts': dict.fromkeys(acquisition.COUNT_FIELDS, 0),
                                           'items': []}


def test_admin_overview_manual_batch_and_audit(admin, coordinator, cnki_catalog, tmp_path, monkeypatch):
    client, headers = admin
    endpoint = '/api/admin/cnki/fulltext'
    profile = tmp_path / 'admin.json'
    profile.write_text(json.dumps({'coordinator_url': coordinator.url, 'coordinator_internal_token': TOKEN}))
    reader_profile = tmp_path / 'reader.json'
    reader_profile.write_text(json.dumps(cnki_catalog.config))
    monkeypatch.setenv('SIFTRA_CNKI_ADMIN_CONFIG', str(profile))
    monkeypatch.setenv('SIFTRA_CNKI_READER_CONFIG', str(reader_profile))
    coordinator.error = 'Bearer ' + TOKEN
    value = client.get(endpoint + '/overview').json()
    assert value['enabled'] and value['configured'] and value['counts']['queued'] == 3
    assert value['counts']['ready_total'] == 2 and value['counts']['failed'] == 0
    assert value['items'][0]['state'] == 'failed' and TOKEN not in json.dumps(value)
    assert 'worker_pid' not in value['items'][0] and 'private_count' not in value['counts']
    assert client.get('/api/admin/cnki/overview').json()['fulltext_queue'] == {
        key: value[key] for key in ('configured', 'counts', 'items')
    }
    for payload in ({'paper_ids': [1, 1]}, {'paper_id': True}, {'paper_ids': []},
                    {'paper_ids': list(range(1, 52))}, {'paper_id': -1}, {'paper_id': 1, 'retry': 1},
                    {'paper_id': 1, 'paper_ids': [1]}):
        assert client.post(endpoint + '/ensure', headers=headers, json=payload).status_code == 422
    assert client.post(endpoint + '/ensure', headers={'Origin': headers['Origin']},
                       json={'paper_id': 1}).status_code == 403
    value = client.post(endpoint + '/ensure', headers=headers, json={'paper_ids': [1, 999], 'retry': True})
    assert value.status_code == 200
    assert [(item['paper_id'], item['state']) for item in value.json()['items']] == [('1', 'queued'), ('999', 'queued')]
    first, second = [call[2] for call in coordinator.calls if call[0] == 'POST']
    assert first['cnki_id'] == cnki_catalog.paper(paper_id=1)['cnki_id']
    assert second['cnki_id'] is None and second['paper_id'] == 999
    assert all(paper['origin'] == 'admin' and paper['retry'] is True for paper in (first, second))
    assert client.post(endpoint + '/ensure', headers=headers, json={'paper_id': 1}).status_code == 200
    assert coordinator.calls[-1][2]['retry'] is False
    with client.app.state.accounts.db() as db:
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='cnki_fulltext_ensure'").fetchone()[0] == 3


def test_mcp_ensure_and_status_dispatch_to_agent_namespace(reader, cnki_catalog, coordinator):
    import asyncio

    from siftra.web.agent_mcp import ResearchMCP

    assert reader.get('/api/agent/v1/capabilities').json()['sources']['cnki'] == {
        'enabled': True, 'api_base': AGENT, 'ensure': False, 'read_only': True,
    }
    unconfigured = ResearchMCP()
    unconfigured.app = reader.app
    assert unconfigured.server()._tool_manager.get_tool('ensure_cnki_resources') is None
    assert unconfigured.server()._tool_manager.get_tool('get_cnki_request') is None

    configure(cnki_catalog, coordinator)
    bridge = ResearchMCP()
    bridge.app = reader.app
    server = bridge.server()
    request = SimpleNamespace(base_url='http://testserver/', client=('127.0.0.1', 1), headers={})
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=request))

    async def exercise():
        ensure = server._tool_manager.get_tool('ensure_cnki_resources').fn
        status = server._tool_manager.get_tool('get_cnki_request').fn
        value = await ensure(ctx, 1)
        assert value['http_status'] == 202 and value['status_url'].endswith(AGENT + '/requests/req_123-CNKI')
        coordinator.state = 'converting'
        value = await status(ctx, value['request_id'])
        assert value['state'] == 'converting' and value['http_status'] == 200
        assert await status(ctx, '../invalid') == {'status': 'error', 'error': 'invalid_request_id'}

    asyncio.run(exercise())
    assert [(item[0], item[1]) for item in coordinator.calls] == [
        ('POST', '/v1/cnki/fulltext/ensure'), ('GET', '/v1/cnki/fulltext/requests/req_123-CNKI'),
    ]


def test_skill_cli_submits_and_polls_cnki_only(tmp_path):
    import os
    import subprocess
    import sys

    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route
    from test_agent_clients import serve
    from test_skill_install import SOURCE, load_script

    calls = []

    async def ensure(request):
        calls.append(('POST', await request.json()))
        return JSONResponse({'state': 'queued', 'request_id': 'request_A-1'}, status_code=202)

    async def status(request):
        calls.append(('GET', request.path_params['request_id']))
        state = 'converting' if len(calls) == 2 else 'ready'
        return JSONResponse({'state': state}, headers={'Retry-After': '1'})

    script = SOURCE / 'scripts/siftra_client.py'
    module = load_script(script)
    app = Starlette(routes=[Route(AGENT + '/papers/1/ensure', ensure, methods=['POST']),
                             Route(AGENT + '/requests/{request_id}', status)])
    with serve(app) as origin:
        def cli(*args):
            result = subprocess.run([sys.executable, '-I', str(script), '--base-url', origin, *args],
                                    capture_output=True, text=True, check=True, timeout=15,
                                    env={**os.environ, 'SIFTRA_SKILL_UPDATE_CHECK': '0'})
            return json.loads(result.stdout)
        assert cli('cnki-ensure', '1', '--retry')['request_id'] == 'request_A-1'
        assert cli('cnki-status', 'request_A-1', '--wait-seconds', '3')['state'] == 'ready'
        client = module.Client(origin, check_updates=False)
        for request_id, wait in (('../unsafe', 0), ('valid', -1), ('valid', 31)):
            with pytest.raises(module.ClientError):
                client.cnki_status(request_id, wait)
        with pytest.raises(module.ClientError, match='cnki_read_only'):
            client.request('/papers/1/ensure', prefix=module.CNKI_PREFIX, method='POST')
    assert calls == [('POST', {'retry': True}), ('GET', 'request_A-1'), ('GET', 'request_A-1')]

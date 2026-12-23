"""Full create_app + real Guard acceptance matrix for Agent/MCP auth and capabilities."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from siftra.web import app as web_app, arxiv, cnki
from siftra.web.agent import PREFIX
from siftra.web.agent_mcp import ResearchMCP
from siftra.web.app import create_app
from siftra.web.resources import ResourceProviders
from test_agent import FakeProvider, agent_site  # noqa: F401
from test_agent_clients import serve
from test_cnki_acquisition import TOKEN, coordinator  # noqa: F401
from test_cnki_reader import cnki_catalog  # noqa: F401
from test_cnki_resources_web import reading  # noqa: F401
from test_web import website  # noqa: F401


ARXIV_REQUEST_ID = 'a' * 64


class FakeArxivCatalog:
    def __init__(self):
        self._paper = {
            'paper_id': '42',
            'arxiv_id': '2501.00042',
            'title': 'Cryogenic RF Amplifier Study',
            'authors_raw': 'Alice Researcher',
            'abstract': 'arXiv fixture paper for Agent auth tests.',
            'versions': [{'version': 1, 'version_date': '2025-01-10T00:00:00Z'}],
            'metadata': {'categories': ['eess.SP']},
            'metadata_coverage': {'scope': 'metadata', 'verified_through': '2025-01-10'},
            'source': 'arxiv',
        }

    def overview(self):
        return {'scope': 'metadata', 'indexed': 1, 'year_range': {'min': 2025, 'max': 2025}}

    def paper(self, paper_id=None, arxiv_id=None):
        if str(paper_id) == '42' or arxiv_id == '2501.00042':
            return dict(self._paper)
        return None

    def search(self, query='', limit=20, cursor=None, **options):
        item = {
            'paper_id': 42,
            'arxiv_id': '2501.00042',
            'title': self._paper['title'],
            'authors_raw': self._paper['authors_raw'],
            'abstract': self._paper['abstract'],
            'categories': ['eess.SP'],
            'year': 2025,
            'year_source': 'arxiv_identifier',
            'requested_version': None,
        }
        return {
            'scope': 'metadata',
            'items': [item],
            'query': {'terms': 'expand', 'groups': []},
            'total': 1,
            'total_exact': True,
            'partial': False,
            'next_cursor': None,
        }

    def with_submission_dates(self, items):
        return [{**item, 'submitted_at': '2025-01-10T00:00:00+00:00', 'submitted_at_source': 'version_1'} for item in items]


class FakeArxivResourcesProvider:
    identifier = 'arxiv-resources'

    def __init__(self):
        self.calls = []

    def links(self, numbers):
        return {}

    def request_policy(self, request):
        if request.method == 'POST' and request.url.path.endswith('/ensure') and request.url.path.startswith('/api/arxiv/'):
            return {'write': True, 'body_limit': 1024}
        return None

    def routes(self):
        async def resources(request):
            self.calls.append(('resources', request.url.path, request.path_params))
            return JSONResponse({
                'paper_id': str(request.path_params['paper_id']),
                'version': int(request.path_params['version']),
                'reading_state': 'ready',
                'status_url': f'/api/arxiv/requests/{ARXIV_REQUEST_ID}',
            })

        async def content(request):
            self.calls.append(('content', request.url.path, dict(request.query_params)))
            return JSONResponse({
                'paper_id': str(request.path_params['paper_id']),
                'version': int(request.path_params['version']),
                'format': request.query_params.get('format', 'markdown'),
                'content': 'Cached arXiv body text',
                'next_cursor': None,
            })

        async def ensure(request):
            payload = await request.json()
            self.calls.append(('ensure', request.url.path, payload))
            return JSONResponse(
                {
                    'state': 'queued',
                    'request_id': ARXIV_REQUEST_ID,
                    'status_url': f'/api/arxiv/requests/{ARXIV_REQUEST_ID}',
                },
                status_code=202,
                headers={'Retry-After': '2'},
            )

        async def status(request):
            self.calls.append(('status', request.url.path, request.path_params['request_id']))
            return JSONResponse({
                'state': 'ready',
                'request_id': request.path_params['request_id'],
                'status_url': f"/api/arxiv/requests/{request.path_params['request_id']}",
            })

        async def archives(request):
            self.calls.append(('archives', request.url.path))
            return JSONResponse({'ok': True})

        return [
            Route('/api/arxiv/papers/{paper_id:int}/versions/{version:int}/resources', resources, methods=['GET']),
            Route('/api/arxiv/papers/{paper_id:int}/versions/{version:int}/content', content, methods=['GET']),
            Route('/api/arxiv/papers/{paper_id:int}/versions/{version:int}/ensure', ensure, methods=['POST']),
            Route('/api/arxiv/requests/{request_id}', status, methods=['GET']),
            Route('/api/resources/arxiv/versions/{version:int}/archives', archives, methods=['POST']),
        ]


def _make_resources(providers):
    box = object.__new__(ResourceProviders)
    box.providers = list(providers)
    box.interface = 'reader'
    return box


def _configure_env(monkeypatch, *, arxiv_cat=None, cnki_cat=None):
    for key in ('SIFTRA_ARXIV_READER_CONFIG', 'SIFTRA_CNKI_READER_CONFIG',
                'SIFTRA_CNKI_ADMIN_CONFIG', 'SIFTRA_CNKI_COORDINATOR_URL', 'SIFTRA_CNKI_INTERNAL_TOKEN'):
        monkeypatch.delenv(key, raising=False)
    if arxiv_cat is not None:
        monkeypatch.setenv('SIFTRA_ARXIV_READER_CONFIG', 'fixture-arxiv')
        monkeypatch.setattr(arxiv, 'configured_catalog', lambda: arxiv_cat)
    else:
        monkeypatch.setattr(arxiv, 'configured_catalog', lambda: None)
    if cnki_cat is not None:
        monkeypatch.setenv('SIFTRA_CNKI_READER_CONFIG', 'fixture-cnki')
        monkeypatch.setattr(cnki, 'Catalog', lambda _: cnki_cat)


def _signin_reader(client, name, password):
    info = client.get('/api/auth/session?prepare=1').json()
    headers = {'Origin': str(client.base_url).rstrip('/'), 'X-CSRF-Token': info['csrf']}
    result = client.post('/api/auth/login', json={'username': name, 'password': password}, headers=headers)
    if result.status_code == 200:
        headers['X-CSRF-Token'] = result.json()['csrf']
    return result, headers


@pytest.mark.parametrize('reader_auth', ['public', 'required'])
@pytest.mark.parametrize('cnki_mode', ['disabled', 'metadata_only', 'with_coordinator'])
def test_auth_and_capability_matrix_rest_openapi_and_mcp(
    agent_site, cnki_catalog, coordinator, monkeypatch, reader_auth, cnki_mode
):
    config, ieee_provider, _ = agent_site
    arxiv_cat = FakeArxivCatalog()
    active_cnki = None
    if cnki_mode != 'disabled':
        active_cnki = cnki_catalog
        cnki_catalog.config.pop('coordinator', None)
        cnki_catalog.config.pop('coordinator_url', None)
        if cnki_mode == 'with_coordinator':
            cnki_catalog.config['coordinator'] = {'url': coordinator.url, 'internal_token': TOKEN}
    _configure_env(monkeypatch, arxiv_cat=arxiv_cat, cnki_cat=active_cnki)
    resources = _make_resources([ieee_provider])
    app = create_app(config, resource_providers=resources, reader_auth=reader_auth)
    app.state.accounts.create('reader_user', 'reader-init-pass')
    with app.state.accounts.db() as db:
        db.execute("UPDATE users SET must_change=0 WHERE username='reader_user'")

    expected_cnki_ro_tools = {
        'search_cnki', 'resolve_cnki', 'get_cnki_paper', 'get_cnki_advisors',
        'get_cnki_references', 'get_cnki_resources', 'read_cnki_content',
    }
    expected_cnki_acq_tools = {'ensure_cnki_resources', 'get_cnki_request'}
    expected_arxiv_ro_tools = {'search_arxiv', 'get_arxiv_paper', 'resolve_arxiv'}
    expected_arxiv_res_tools = {
        'get_arxiv_resources', 'read_arxiv_content', 'ensure_arxiv_resources', 'get_arxiv_request',
    }
    expected_core_tools = {
        'capabilities', 'get_ingestion_status', 'search_unified', 'search_papers', 'get_paper',
        'ensure_resources', 'get_request', 'read_content', 'get_pdf',
    }

    with TestClient(app) as client:
        # 1. Reader & Admin boundaries for anonymous caller.
        reader_status = 200 if reader_auth == 'public' else 401
        for path in ('/api/papers', '/api/search/unified', '/api/arxiv/papers', '/api/arxiv/papers/42'):
            resp = client.get(path)
            assert resp.status_code == reader_status
            if reader_auth == 'required':
                assert resp.json()['error'] == 'authentication_required'
        if active_cnki is not None:
            for path in ('/api/cnki/papers', '/api/cnki/papers/1', '/api/cnki/papers/1/resources'):
                resp = client.get(path)
                assert resp.status_code == reader_status
                if reader_auth == 'required':
                    assert resp.json()['error'] == 'authentication_required'
        assert client.get('/api/me/favorites').status_code == 401
        for admin_path in ('/admin/', '/api/admin/runs', '/api/admin/users'):
            assert client.get(admin_path).status_code == 404

        # 2. Capabilities single source of truth.
        caps = client.get(PREFIX + '/capabilities').json()
        assert caps['authentication'] == 'none'
        assert caps['sources']['ieee'] == {'enabled': True, 'api_base': PREFIX, 'ensure': True, 'read_only': False}
        assert caps['sources']['arxiv'] == {
            'enabled': True, 'api_base': PREFIX + '/arxiv', 'versioned': True,
            'resources_enabled': False, 'ensure': False, 'read_only': True,
        }
        if cnki_mode == 'disabled':
            assert 'cnki' not in caps['sources']
            assert client.get(PREFIX + '/cnki/papers').status_code == 404
        elif cnki_mode == 'metadata_only':
            assert caps['sources']['cnki'] == {
                'enabled': True, 'api_base': PREFIX + '/cnki', 'ensure': False, 'read_only': True,
            }
        else:
            assert caps['sources']['cnki'] == {
                'enabled': True, 'api_base': PREFIX + '/cnki', 'ensure': True, 'read_only': False,
            }

        # 3. OpenAPI strictly matches capabilities (never /api/cnki/...).
        schema = client.get(PREFIX + '/openapi.json').json()
        assert schema['servers'] == [{'url': PREFIX}]
        assert not any(path.startswith('/api/cnki') or path.startswith('/api/arxiv') for path in schema['paths'])
        assert '/arxiv/papers' in schema['paths']
        assert '/arxiv/papers/{paper_id}/versions/{version}/ensure' not in schema['paths']
        if cnki_mode == 'disabled':
            assert not any(path.startswith('/cnki/') for path in schema['paths'])
        else:
            assert '/cnki/papers' in schema['paths'] and '/cnki/papers/{paper_id}/content' in schema['paths']
            if cnki_mode == 'metadata_only':
                assert '/cnki/papers/{paper_id}/ensure' not in schema['paths']
                assert '/cnki/requests/{request_id}' not in schema['paths']
            else:
                assert '/cnki/papers/{paper_id}/ensure' in schema['paths']
                assert '/cnki/requests/{request_id}' in schema['paths']

        # 4. Unified search detail_url points into /api/agent/v1/* and is anonymously readable.
        unified = client.get(PREFIX + '/search')
        assert unified.status_code == 200
        items = unified.json()['items']
        assert items
        for item in items:
            url = item['detail_url']
            assert url.startswith(PREFIX + '/')
            assert client.get(url).status_code == 200

        # 5. CNKI Agent namespace endpoints & acquisition status_url.
        if active_cnki is not None:
            for ro_path in (
                PREFIX + '/cnki/papers',
                PREFIX + '/cnki/overview',
                PREFIX + '/cnki/advisors',
                PREFIX + '/cnki/papers/1',
                PREFIX + '/cnki/papers/1/references',
                PREFIX + '/cnki/papers/1/resources',
                PREFIX + '/cnki/papers/1/cited-by',
            ):
                assert client.get(ro_path).status_code == 200, ro_path
            detail_acq = client.get(PREFIX + '/cnki/papers/1').json()['paper']['acquisition']
            res_acq = client.get(PREFIX + '/cnki/papers/1/resources').json()['acquisition']
            ensure_resp = client.post(PREFIX + '/cnki/papers/1/ensure', json={'retry': False})
            if cnki_mode == 'metadata_only':
                assert detail_acq['state'] == 'not_configured'
                assert res_acq['state'] == 'not_configured'
                assert ensure_resp.status_code == 503
                assert ensure_resp.json()['error'] == 'cnki_acquisition_not_configured'
            else:
                expected_status_url = PREFIX + '/cnki/requests/' + coordinator.request_id
                assert detail_acq['status_url'] == expected_status_url
                assert res_acq['status_url'] == expected_status_url
                assert ensure_resp.status_code == 202
                assert ensure_resp.json()['status_url'] == expected_status_url
                poll = client.get(expected_status_url)
                assert poll.status_code == 200 and poll.json()['status_url'] == expected_status_url

        # 6. Signed-in reader session retains full Reader API access even when reader_auth='required'.
        login, _ = _signin_reader(client, 'reader_user', 'reader-init-pass')
        assert login.status_code == 200
        assert client.get('/api/papers').status_code == 200
        assert client.get('/api/arxiv/papers').status_code == 200
        assert client.get('/api/me/favorites').status_code == 200
        if active_cnki is not None:
            assert client.get('/api/cnki/papers').status_code == 200

    # 7. Real Streamable HTTP MCP tools/list & tools/call under the exact same create_app + Guard.
    with serve(app) as origin:
        async def exercise_mcp():
            async with httpx.AsyncClient(trust_env=False) as http_client, streamable_http_client(
                origin + PREFIX + '/mcp', http_client=http_client
            ) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    names = {tool.name for tool in listed.tools}
                    expected_tools = set(expected_core_tools) | expected_arxiv_ro_tools
                    assert expected_arxiv_res_tools.isdisjoint(names)
                    if cnki_mode == 'metadata_only':
                        expected_tools |= expected_cnki_ro_tools
                    elif cnki_mode == 'with_coordinator':
                        expected_tools |= expected_cnki_ro_tools | expected_cnki_acq_tools
                    assert names == expected_tools

                    async def call(name, args=None):
                        result = await session.call_tool(name, args or {})
                        assert not result.isError, (name, result)
                        return result.structuredContent

                    mcp_caps = await call('capabilities')
                    assert mcp_caps['sources'] == caps['sources']
                    assert (await call('search_arxiv', {'q': 'RF'}))['http_status'] == 200
                    assert (await call('get_arxiv_paper', {'paper_id': 42}))['http_status'] == 200
                    assert (await call('resolve_arxiv', {'identifier': '2501.00042'}))['http_status'] == 200
                    if active_cnki is not None:
                        assert (await call('search_cnki', {'query': 'LNA'}))['http_status'] == 200
                        paper_res = await call('get_cnki_paper', {'paper_id': 1})
                        assert paper_res['http_status'] == 200
                        assert (await call('get_cnki_advisors'))['http_status'] == 200
                        assert (await call('get_cnki_references', {'paper_id': 1}))['http_status'] == 200
                        assert (await call('get_cnki_resources', {'paper_id': 1}))['http_status'] == 200
                        if cnki_mode == 'with_coordinator':
                            ensured = await call('ensure_cnki_resources', {'paper_id': 1})
                            assert ensured['http_status'] == 202
                            assert ensured['status_url'] == origin + PREFIX + '/cnki/requests/' + coordinator.request_id
                            polled = await call('get_cnki_request', {'request_id': coordinator.request_id})
                            assert polled['http_status'] == 200

        asyncio.run(exercise_mcp())


def test_arxiv_resources_delegation_and_strict_reader_auth(agent_site, monkeypatch):
    config, ieee_provider, _ = agent_site
    arxiv_cat = FakeArxivCatalog()
    arxiv_provider = FakeArxivResourcesProvider()
    _configure_env(monkeypatch, arxiv_cat=arxiv_cat, cnki_cat=None)

    # Without arxiv-resources provider: POST ensure is rejected with 405 read_only.
    app_ro = create_app(config, resource_providers=_make_resources([ieee_provider]), reader_auth='required')
    with TestClient(app_ro) as client:
        assert client.post(PREFIX + '/arxiv/papers/42/versions/1/ensure', json={'retry': False}).status_code == 405
        assert client.get(PREFIX + '/arxiv/papers/42/versions/1/resources').status_code == 404

    # With arxiv-resources provider enabled: 4 delegated routes work under /api/agent/v1/arxiv,
    # while direct /api/arxiv/* stays 401 under reader_auth='required'.
    app = create_app(config, resource_providers=_make_resources([ieee_provider, arxiv_provider]), reader_auth='required')
    with TestClient(app) as client:
        caps = client.get(PREFIX + '/capabilities').json()
        assert caps['sources']['arxiv'] == {
            'enabled': True, 'api_base': PREFIX + '/arxiv', 'versioned': True,
            'resources_enabled': True, 'ensure': True, 'read_only': False,
        }
        schema = client.get(PREFIX + '/openapi.json').json()
        for path in (
            '/arxiv/papers/{paper_id}/versions/{version}/resources',
            '/arxiv/papers/{paper_id}/versions/{version}/content',
            '/arxiv/papers/{paper_id}/versions/{version}/ensure',
            '/arxiv/requests/{request_id}',
        ):
            assert path in schema['paths']

        # Direct Reader /api/arxiv/* endpoints MUST still return 401 anonymously.
        origin = {'Origin': 'http://testserver'}
        for path in (
            '/api/arxiv/papers',
            '/api/arxiv/papers/42/versions/1/resources',
            '/api/arxiv/papers/42/versions/1/content',
            f'/api/arxiv/requests/{ARXIV_REQUEST_ID}',
        ):
            assert client.get(path).status_code == 401
        assert client.post('/api/arxiv/papers/42/versions/1/ensure', json={'retry': False}, headers=origin).status_code == 401
        assert client.post('/api/resources/arxiv/versions/1/archives', json={}, headers=origin).status_code == 401

        # Delegated Agent /api/agent/v1/arxiv/* endpoints succeed and rewrite status_url.
        res = client.get(PREFIX + '/arxiv/papers/42/versions/1/resources')
        assert res.status_code == 200
        assert res.json()['status_url'] == f'{PREFIX}/arxiv/requests/{ARXIV_REQUEST_ID}'
        content = client.get(PREFIX + '/arxiv/papers/42/versions/1/content?format=markdown')
        assert content.status_code == 200 and content.json()['content'] == 'Cached arXiv body text'
        ensured = client.post(PREFIX + '/arxiv/papers/42/versions/1/ensure', json={'retry': True})
        assert ensured.status_code == 202 and ensured.headers['Retry-After'] == '2'
        assert ensured.json()['status_url'] == f'{PREFIX}/arxiv/requests/{ARXIV_REQUEST_ID}'
        polled = client.get(f'{PREFIX}/arxiv/requests/{ARXIV_REQUEST_ID}')
        assert polled.status_code == 200 and polled.json()['status_url'] == f'{PREFIX}/arxiv/requests/{ARXIV_REQUEST_ID}'
        # Non-delegated provider archive route cannot be reached under Agent namespace.
        assert client.post(PREFIX + '/arxiv/versions/1/archives', json={}).status_code == 405
        assert client.post(PREFIX + '/arxiv/papers/42/versions/1/ensure', content=' ' * 1025).status_code == 413

    with serve(app) as origin_url:
        async def exercise_arxiv_mcp():
            async with httpx.AsyncClient(trust_env=False) as http_client, streamable_http_client(
                origin_url + PREFIX + '/mcp', http_client=http_client
            ) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    names = {tool.name for tool in (await session.list_tools()).tools}
                    assert {'get_arxiv_resources', 'read_arxiv_content',
                            'ensure_arxiv_resources', 'get_arxiv_request'} <= names
                    r1 = (await session.call_tool('get_arxiv_resources', {'paper_id': 42, 'version': 1})).structuredContent
                    assert r1['http_status'] == 200
                    r2 = (await session.call_tool('read_arxiv_content', {'paper_id': 42, 'version': 1})).structuredContent
                    assert r2['http_status'] == 200 and r2['content'] == 'Cached arXiv body text'
                    r3 = (await session.call_tool('ensure_arxiv_resources', {'paper_id': 42, 'version': 1})).structuredContent
                    assert r3['http_status'] == 202
                    assert r3['status_url'] == f'{origin_url}{PREFIX}/arxiv/requests/{ARXIV_REQUEST_ID}'
                    r4 = (await session.call_tool('get_arxiv_request', {'request_id': ARXIV_REQUEST_ID})).structuredContent
                    assert r4['http_status'] == 200
                    bad = (await session.call_tool('get_arxiv_request', {'request_id': '../admin'})).structuredContent
                    assert bad['error'] == 'invalid_request_id'

        asyncio.run(exercise_arxiv_mcp())


def test_guard_write_whitelist_body_limits_rate_limit_and_cnki_files(
    agent_site, reading, monkeypatch
):
    config, ieee_provider, _ = agent_site
    catalog, _, _, version = reading
    arxiv_cat = FakeArxivCatalog()
    _configure_env(monkeypatch, arxiv_cat=arxiv_cat, cnki_cat=catalog)

    for mode in ('public', 'required'):
        app = create_app(config, resource_providers=_make_resources([ieee_provider]), reader_auth=mode)
        with TestClient(app) as client:
            # Strict read-only enforcement for non-whitelisted methods in BOTH public and required modes.
            for method, path in (
                ('POST', PREFIX + '/papers'),
                ('POST', PREFIX + '/search'),
                ('POST', PREFIX + '/cnki/papers'),
                ('POST', PREFIX + '/cnki/papers/1'),
                ('POST', PREFIX + '/arxiv/papers'),
                ('PUT', PREFIX + '/papers/100/ensure'),
                ('DELETE', PREFIX + '/cnki/papers/1/ensure'),
                ('POST', PREFIX + '/cnki/archives'),
            ):
                resp = client.request(method, path, json={})
                assert resp.status_code == 405, (mode, method, path, resp.status_code)
                assert resp.json()['error'] == 'read_only'
                assert resp.headers['Allow'] == 'GET, HEAD'

            # Exact body limits on whitelisted POST endpoints.
            assert client.post(PREFIX + '/papers/100/ensure', content=' ' * 4097).status_code == 413
            assert client.post(PREFIX + '/cnki/papers/1/ensure', content=' ' * 1025).status_code == 413
            assert client.post(PREFIX + '/mcp', content=' ' * 65537).status_code == 413

    # Under reader_auth='required': CNKI content/PDF/asset downloads work under /api/agent/v1/cnki,
    # while direct /api/cnki/* and /api/resources/cnki/* return 401.
    app_req = create_app(config, resource_providers=_make_resources([ieee_provider]), reader_auth='required')
    with TestClient(app_req) as client:
        assert client.get('/api/cnki/papers/1/content').status_code == 401
        assert client.get('/api/cnki/papers/1/files/pdf').status_code == 401
        assert client.get('/api/resources/cnki/papers/1/pdf').status_code == 401

        content = client.get(PREFIX + '/cnki/papers/1/content')
        assert content.status_code == 200 and content.json()['version'] == version
        assets = content.json().get('assets', [])
        assert assets
        for asset in assets:
            assert asset['url'].startswith(PREFIX + '/cnki/papers/1/assets/')
            assert client.get(asset['url']).status_code == 200
            reader_asset = '/api/cnki/' + asset['url'].removeprefix(PREFIX + '/cnki/')
            assert client.get(reader_asset).status_code == 401
        res = client.get(PREFIX + '/cnki/papers/1/resources').json()
        assert res['resources']['pdf']['download_url'] == PREFIX + '/cnki/papers/1/files/pdf?download=1'
        assert res['resources']['pdf']['resource_url'] == PREFIX + '/cnki/papers/1/files/pdf'
        assert 'archive_prepare_url' not in res['resources']['pdf']
        assert client.get(PREFIX + '/cnki/papers/1/files/pdf').content.startswith(b'%PDF-')
        assert client.head(PREFIX + '/cnki/papers/1/pdf').status_code == 200

    # Search rate limiting covers all 4 Agent search paths consistently with Reader.
    monkeypatch.setattr(web_app.SearchRateLimiter, 'allow', lambda *_: False)
    app_limited = create_app(config, resource_providers=_make_resources([ieee_provider]), reader_auth='required')
    with TestClient(app_limited) as client:
        for path in (
            PREFIX + '/papers',
            PREFIX + '/search',
            PREFIX + '/arxiv/papers',
            PREFIX + '/cnki/papers',
        ):
            resp = client.get(path)
            assert resp.status_code == 429 and resp.json()['error'] == 'rate_limited', path

    # ResearchMCP.request strictly rejects non-/api/agent/v1 prefixes, traversal, admin and /api/me.
    bridge = ResearchMCP()
    bridge.app = app_req
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(
        base_url='http://testserver/', client=('127.0.0.1', 1), headers={}
    )))
    for prefix, path in (
        ('/api/admin', '/users'),
        ('/api/me', '/favorites'),
        ('/api/cnki', '/papers'),
        ('/api/arxiv', '/papers'),
        (PREFIX, '/../admin/users'),
        (PREFIX, '/%2e%2e/admin/users'),
        (PREFIX, '/../../api/me/favorites'),
        (PREFIX, '/papers/100?q=1'),
        (PREFIX, '/papers\\100'),
    ):
        result = asyncio.run(bridge.request(ctx, path, prefix=prefix))
        assert result == {'status': 'error', 'error': 'invalid_request_path'}, (prefix, path, result)

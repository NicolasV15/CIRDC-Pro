import json
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from siftra.web.agent import AgentAPI, PREFIX, public_resource
from siftra.web.agent_ingestion import build_ingestion_status, build_not_found_hint, sanitize_queue
from siftra.web.agent_schema import specification


class _DummyProvider:
    def __init__(self, state='pending', queue=None):
        self.state = state
        self.queue = queue
        self.ensure_calls = 0

    def agent_capabilities(self):
        return {'content': True, 'pdf': True}

    def agent_snapshot(self, aid, kind, reference=None):
        val = {'state': self.state, 'jobs': [{'id': 'j1', 'kind': 'ieee_html', 'state': 'queued'}]}
        if self.queue is not None:
            val['queue'] = self.queue
        return val

    def agent_ensure(self, aid, kind, peer, retry=False, context=None):
        self.ensure_calls += 1
        return self.agent_snapshot(aid, kind)


class _DummyResources:
    def __init__(self, provider):
        self.providers = [provider]

    def agent_provider(self, kind):
        return self.providers[0]


def test_sanitize_queue_and_public_resource_passthrough():
    raw = {
        'queue_state': 'queued', 'position': 5, 'ahead_count': 4, 'queue_total': 20,
        'active_workers': 3, 'eta_seconds': 120, 'eta_range_seconds': [84, 168],
        'eta_basis': 'rolling_throughput_60m', 'eta_sample_size': 15,
        'eta_unavailable_reason': None, 'sampled_at': 1800000000.0,
        'secret_host': 'example.invalid',
    }
    res = public_resource({'state': 'pending', 'jobs': [], 'queue': raw}, '100', 'content')
    assert 'secret_host' not in json.dumps(res)
    assert res['queue']['position'] == 5
    assert res['queue']['ahead_count'] == 4
    assert res['queue']['eta_seconds'] == 120
    assert res['queue']['eta_range_seconds'] == [84, 168]

    assert sanitize_queue({'queue_state': 'bogus', 'position': 1}) is None


def test_zero_wait_ensure_not_found_hint_and_ingestion_status(tmp_path, monkeypatch):
    monkeypatch.setenv('CIRDC_WEB_STATE_DIR', str(tmp_path))
    queue = {
        'queue_state': 'queued', 'position': 4, 'ahead_count': 3, 'queue_total': 10,
        'active_workers': 2, 'eta_seconds': 90, 'eta_range_seconds': [63, 126],
        'eta_basis': 'rolling_throughput_60m', 'eta_sample_size': 12,
        'eta_unavailable_reason': None, 'sampled_at': 1800000000.0,
    }
    prov = _DummyProvider(state='pending', queue=queue)

    def papers(req):
        return JSONResponse({'items': []})

    def paper(req):
        if req.path_params['number'] == '100':
            return JSONResponse({'paper': {'number': '100', 'record': {'articleTitle': 'Test'}}})
        return JSONResponse({'error': 'not_found'}, status_code=404)

    fake_summary = {
        'sampled_at': 1800000000.0,
        'active_workers': 4,
        'circuit_state': 'closed',
        'paused': False,
        'active_ingestion': True,
        'active_new_venues_shards': 120,
        'catalog_stale': False,
        'summary_eta_seconds': 600,
        'catalog': {'Conferences:2026': {'kind': 'Conferences', 'year': 2026, 'state': 'healthy', 'stale': False, 'last_success_at': 1799999900.0, 'consecutive_failures': 0}},
        'queues': [{'scope': 'fetch:new_venues', 'status': 'active', 'pending': 119, 'running': 1, 'done': 10, 'total': 130, 'active_workers': 4, 'eta_seconds': 600, 'eta_range_seconds': [420, 840], 'eta_basis': 'rolling_throughput_30m', 'eta_sample_size': 10, 'eta_unavailable_reason': None}],
        'queued_shards': [{
            'kind': 'Conferences', 'series_number': '1000709', 'edition_number': '11781847',
            'year': 2026, 'venue_title': '2026 IEEE ESSERC', 'scope': 'fetch:new_venues',
            'queue': {
                'queue_state': 'queued', 'position': 20, 'ahead_count': 19, 'queue_total': 120,
                'active_workers': 4, 'eta_seconds': 100, 'eta_range_seconds': [70, 140],
                'eta_basis': 'rolling_throughput_30m', 'eta_sample_size': 10,
                'eta_unavailable_reason': None, 'sampled_at': 1800000000.0,
            },
        }],
    }
    monkeypatch.setattr('siftra.web.agent_ingestion.fetch_coordinator_ingestion', lambda _cfg, **kw: fake_summary)

    api = AgentAPI(_DummyResources(prov), papers, paper, index_status=lambda: {'phase': 'ready'})
    app = Starlette(routes=api.routes())
    with TestClient(app) as client:
        caps = client.get(PREFIX + '/capabilities').json()
        assert caps['limits']['wait_seconds_default'] == 0
        assert caps['queue_progress'] is True
        assert caps['ingestion_status_url'] == PREFIX + '/ingestion/status'

        # Default ensure (no wait_seconds supplied) returns 202 immediately with queue progress.
        resp = client.post(PREFIX + '/papers/100/ensure', json={'resources': ['content']})
        assert resp.status_code == 202
        body = resp.json()
        assert body['pending'] is True
        assert body['resources']['content']['queue']['ahead_count'] == 3
        assert body['resources']['content']['queue']['eta_seconds'] == 90

        # 404 not_found includes ingestion_hint and ingestion_status_url.
        nf = client.get(PREFIX + '/papers/99999999')
        assert nf.status_code == 404
        nf_body = nf.json()
        assert nf_body['error'] == 'not_found'
        assert nf_body['ingestion_status_url'] == PREFIX + '/ingestion/status?source=ieee'
        assert nf_body['ingestion_hint']['active_new_venues_shards'] == 120

        # Dedicated ingestion/status matches ESSERC 2026 shard cleanly.
        st = client.get(PREFIX + '/ingestion/status?source=ieee&venue=ESSERC&year=2026')
        assert st.status_code == 200
        st_body = st.json()
        assert len(st_body['matches']) == 1
        assert st_body['matches'][0]['edition_number'] == '11781847'
        assert st_body['matches'][0]['queue']['ahead_count'] == 19
        assert st_body['matches'][0]['queue']['eta_seconds'] == 100

        # Strict input validation rejects bad source/year/publication_number.
        assert client.get(PREFIX + '/ingestion/status?source=invalid').status_code == 422
        assert client.get(PREFIX + '/ingestion/status?year=abcd').status_code == 422
        assert client.get(PREFIX + '/ingestion/status?publication_number=abc').status_code == 422

        # OpenAPI spec documents /ingestion/status and wait_seconds default 0.
        spec = specification(capabilities=caps)
        assert '/ingestion/status' in spec['paths']
        assert spec['components']['schemas']['QueueProgress']['required'] == ['queue_state', 'position', 'ahead_count']


def test_not_found_resilience_backlog_detection_and_sampled_at_sanitization(tmp_path, monkeypatch):
    monkeypatch.setenv('CIRDC_WEB_STATE_DIR', str(tmp_path))

    # Malformed config must NOT turn 404 into 503.
    class BrokenConfig:
        @property
        def web(self):
            raise RuntimeError('broken config')

    hint = build_not_found_hint(BrokenConfig(), index_status=lambda: {'phase': 'ready', 'backlog': 7})
    assert hint['available'] is False
    assert hint['index_catching_up'] is True

    # Non-numeric sampled_at object must be stripped/replaced with a finite number.
    status = build_ingestion_status(
        None,
        source='ieee',
        index_status=lambda: {'phase': 'ready', 'backlog': 7},
        summary={
            'available': True,
            'sampled_at': {'injected': 'object'},
            'active_workers': 2,
            'circuit_state': 'closed',
            'paused': False,
            'active_ingestion': False,
            'active_new_venues_shards': 0,
            'catalog_stale': False,
            'shards_truncated': True,
            'catalog': {'Conferences:2026': {'kind': 'Conferences', 'year': 2026, 'state': 'stale', 'stale': True, 'last_success_at': None, 'consecutive_failures': 0}},
            'queues': [],
            'queued_shards': [],
        },
    )
    ieee = status['sources']['ieee']
    assert isinstance(ieee['sampled_at'], float)
    assert ieee['index_catching_up'] is True
    assert ieee['active_ingestion'] is True
    assert ieee['shards_truncated'] is True
    assert ieee['catalog']['Conferences:2026']['state'] == 'stale'


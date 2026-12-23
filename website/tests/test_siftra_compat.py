"""One-release silent compatibility tests for the CIRDC -> Siftra website transition."""
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from siftra import author_profiles, compat, provider
from siftra.config import Config
from siftra.web import access, account_api, agent_guidance, resources, settings
from siftra.web.app import create_app
from test_agent import agent_site, website  # noqa: F401

SKILL_ROOT = Path(__file__).parents[1] / '.agents/skills/siftra-research'


def _load_script(path):
    spec = importlib.util.spec_from_file_location(path.stem + '_compat', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_env_get_falls_back_to_cirdc_and_prefers_siftra(monkeypatch):
    monkeypatch.delenv('SIFTRA_WEB_STATE', raising=False)
    monkeypatch.setenv('CIRDC_WEB_STATE', '/tmp/legacy-state')
    compat._WARNED.clear()
    with pytest.warns(DeprecationWarning, match='CIRDC_WEB_STATE'):
        assert compat.env_get('SIFTRA_WEB_STATE', 'CIRDC_WEB_STATE') == '/tmp/legacy-state'

    monkeypatch.setenv('SIFTRA_WEB_STATE', '/tmp/new-state')
    assert compat.env_get('SIFTRA_WEB_STATE', 'CIRDC_WEB_STATE') == '/tmp/new-state'


def test_web_state_dir_falls_back_to_cirdc_env_and_legacy_home_dir(tmp_path, monkeypatch):
    legacy_env = tmp_path / 'env-legacy-state'
    monkeypatch.delenv('SIFTRA_WEB_STATE', raising=False)
    monkeypatch.setenv('CIRDC_WEB_STATE', str(legacy_env))
    assert settings.state_dir() == legacy_env

    monkeypatch.delenv('CIRDC_WEB_STATE', raising=False)
    fake_home = tmp_path / 'home'
    legacy_dir = fake_home / '.local/state/cirdc-web'
    legacy_dir.mkdir(parents=True)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: fake_home))
    assert settings.state_dir() == legacy_dir

    primary_dir = fake_home / '.local/state/siftra-web'
    primary_dir.mkdir(parents=True)
    assert settings.state_dir() == primary_dir


def test_entry_points_fallback_for_web_resources_and_author_and_metadata_providers(tmp_path, monkeypatch):
    class FakeEP:
        def __init__(self, name, factory):
            self.name = name
            self._factory = factory

        def load(self):
            return self._factory

    class DummyProvider:
        def __init__(self, config, session=None, limiter=None):
            self.config = config

        def routes(self):
            return []

    def fake_eps(group=None):
        if group == 'cirdc.web_resources':
            return [FakeEP('legacy_res', DummyProvider)]
        if group == 'cirdc.author_providers':
            return [FakeEP('ieee', DummyProvider)]
        if group == 'cirdc.metadata_providers':
            return [FakeEP('ieee', DummyProvider)]
        return []

    cfg = Config(tmp_path, tmp_path / 'state', {})
    monkeypatch.delenv('SIFTRA_WEB_RESOURCE_PROVIDERS', raising=False)
    monkeypatch.setenv('CIRDC_WEB_RESOURCE_PROVIDERS', 'legacy_res')
    monkeypatch.setattr(resources, 'entry_points', fake_eps)
    loaded_res = resources.ResourceProviders(cfg, interface='reader')
    assert len(loaded_res.providers) == 1
    assert isinstance(loaded_res.providers[0], DummyProvider)

    monkeypatch.delenv('SIFTRA_AUTHOR_PROVIDER', raising=False)
    monkeypatch.delenv('CIRDC_AUTHOR_PROVIDER', raising=False)
    monkeypatch.setattr(author_profiles, 'entry_points', fake_eps)
    assert isinstance(author_profiles.load_author_provider(cfg), DummyProvider)

    monkeypatch.delenv('SIFTRA_METADATA_PROVIDER', raising=False)
    monkeypatch.delenv('CIRDC_METADATA_PROVIDER', raising=False)
    monkeypatch.setattr(provider, 'entry_points', fake_eps)
    assert isinstance(provider.load_metadata_provider(cfg), DummyProvider)


def test_legacy_skill_route_and_llms_txt_and_client_id_header_compat(agent_site):  # noqa: F811
    config, prov, res = agent_site
    observed_contexts = []
    original_ensure = prov.agent_ensure

    def spy_ensure(number, kind, peer, retry=False, context=None):
        observed_contexts.append(context)
        return original_ensure(number, kind, peer, retry=retry)

    prov.agent_ensure = spy_ensure
    with TestClient(create_app(config, resource_providers=res, reader_auth='required'), base_url='http://127.0.0.1') as client:
        new_skill = client.get('/api/agent/v1/skills/siftra-research/SKILL.md')
        old_skill = client.get('/api/agent/v1/skills/cirdc-research/SKILL.md')
        assert new_skill.status_code == 200
        assert old_skill.status_code == 200
        assert old_skill.text == new_skill.text

        llms = client.get('/llms.txt')
        assert llms.status_code == 200
        assert 'Siftra' in llms.text
        assert '/api/agent/v1/skills/siftra-research/SKILL.md' in llms.text

        resp = client.post(
            '/api/agent/v1/papers/1001/ensure',
            json={'resources': ['content'], 'wait_seconds': 0},
            headers={'x-cirdc-client-id': 'legacy-client-42'},
        )
        assert resp.status_code in (200, 202)
        expected_owner = hashlib.sha256(b'api:legacy-client-42').hexdigest()
        assert observed_contexts and observed_contexts[-1]['owner'] == expected_owner


def test_legacy_cirdc_reader_cookie_and_dual_cookie_logout(tmp_path, monkeypatch):
    monkeypatch.setenv('SIFTRA_WEB_STATE', str(tmp_path / 'state'))
    monkeypatch.delenv('CIRDC_WEB_STATE', raising=False)
    monkeypatch.delenv('SIFTRA_WEB_READER_AUTH', raising=False)
    monkeypatch.setenv('CIRDC_WEB_READER_AUTH', 'required')
    assert access.authentication_required('reader') is True
    monkeypatch.delenv('SIFTRA_WEB_REGISTRATION', raising=False)
    monkeypatch.setenv('CIRDC_WEB_REGISTRATION', 'open')
    assert account_api.registration_open('reader', False) is True

    app = create_app(Config(tmp_path, tmp_path / 'runtime', {}), interface='reader')
    accounts = app.state.accounts
    accounts.create('alice', 'SiftraPass123!', 'reader')
    accounts.reset('alice', 'SiftraPass123!', must_change=False, actor='test')
    token, _ = accounts.login('alice', 'SiftraPass123!', 'reader', '127.0.0.1')

    with TestClient(app, base_url='http://127.0.0.1') as client:
        client.cookies.set('cirdc_reader', token)
        sess = client.get('/api/auth/session')
        assert sess.status_code == 200
        body = sess.json()
        assert body['user']['username'] == 'alice'
        csrf = body['csrf']

        out = client.post(
            '/api/auth/logout',
            headers={'origin': 'http://127.0.0.1', 'x-csrf-token': csrf},
        )
        assert out.status_code == 200
        set_cookies = out.headers.get_list('set-cookie')
        assert any(h.startswith('siftra_reader=') for h in set_cookies)
        assert any(h.startswith('cirdc_reader=') for h in set_cookies)


def test_skill_client_and_installer_legacy_config_and_manifest_compat(tmp_path, monkeypatch):
    home = tmp_path / 'user'
    legacy_cfg = home / '.config/cirdc/research.json'
    legacy_cfg.parent.mkdir(parents=True)
    legacy_cfg.write_text(json.dumps({'base_url': 'https://legacy.example.org'}), encoding='utf-8')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    monkeypatch.delenv('SIFTRA_BASE_URL', raising=False)
    monkeypatch.delenv('CIRDC_BASE_URL', raising=False)

    client_mod = _load_script(SKILL_ROOT / 'scripts/siftra_client.py')
    client = client_mod.Client(check_updates=False)
    assert client.base_url == 'https://legacy.example.org'

    installer_mod = _load_script(SKILL_ROOT / 'scripts/install_skill.py')
    manifest = json.loads((SKILL_ROOT / 'version.json').read_text(encoding='utf-8'))
    legacy_manifest = {**manifest, 'name': 'cirdc-research'}
    assert installer_mod.validate_manifest(legacy_manifest, check_runtime=False)['name'] == 'cirdc-research'


def test_legacy_skill_manifest_and_client_alias_and_unavailable_route(agent_site, monkeypatch):  # noqa: F811
    config, _prov, res = agent_site
    with TestClient(create_app(config, resource_providers=res, reader_auth='required'), base_url='http://127.0.0.1') as client:
        manifest_resp = client.get('/api/agent/v1/skills/cirdc-research/version.json')
        assert manifest_resp.status_code == 200
        legacy_manifest = manifest_resp.json()
        assert legacy_manifest['name'] == 'cirdc-research'
        assert 'scripts/cirdc_client.py' in legacy_manifest['files']
        assert 'scripts/siftra_client.py' not in legacy_manifest['files']

        legacy_client = client.get('/api/agent/v1/skills/cirdc-research/scripts/cirdc_client.py')
        assert legacy_client.status_code == 200
        entry = legacy_manifest['files']['scripts/cirdc_client.py']
        assert hashlib.sha256(legacy_client.content).hexdigest() == entry['sha256']
        assert len(legacy_client.content) == entry['bytes']

        monkeypatch.setenv('SIFTRA_AGENT_SKILL_UNAVAILABLE', '1')
        assert agent_guidance.guidance_root().is_dir()
        assert client.get('/api/agent/v1/skills/siftra-research/SKILL.md').status_code == 503
        assert client.get('/api/agent/v1/skills/cirdc-research/SKILL.md').status_code == 503


def test_author_bridge_and_cnki_reader_accept_both_siftra_and_cirdc_identities(tmp_path, monkeypatch):
    import pymysql
    from siftra import author_jobs
    from siftra.author_profiles import AuthorError
    from siftra.web import cnki

    expected_uuid = '11111111-1111-4111-8111-111111111111'

    class FakeStore:
        def __init__(self, app_name, mode='siftra_only', instance_id=expected_uuid):
            self._app_name = app_name
            self._mode = mode
            self._instance_id = instance_id
            self.queries = []
            self.db = SimpleNamespace(open=False, close=lambda: None)

        def execute(self, sql, *args):
            self.queries.append(sql)
            row = [{'singleton': 1, 'application': self._app_name, 'schema_version': 4, 'instance_id': self._instance_id}]
            if 'siftra_identity' in sql:
                if self._mode == 'siftra_only':
                    return row
                if self._mode == 'multi_row':
                    return [*row, {'singleton': 2, 'application': self._app_name, 'schema_version': 4, 'instance_id': self._instance_id}]
                if self._mode == 'dual_table':
                    return []
                if self._mode == 'legacy_1146':
                    raise pymysql.err.ProgrammingError(1146, "Table 'db.siftra_identity' doesn't exist")
                if self._mode == 'permission_denied':
                    raise pymysql.err.ProgrammingError(1142, 'SELECT command denied')
                if self._mode == 'cursor_closed':
                    raise pymysql.err.ProgrammingError('Cursor closed')
                return []
            if 'cirdc_identity' in sql:
                if self._mode in ('legacy_1146', 'dual_table'):
                    return row
                raise pymysql.err.ProgrammingError(1146, "Table 'db.cirdc_identity' doesn't exist")
            return []

    class FakeRepo:
        def __init__(self, store, state_dir):
            self.store = store

        def ready(self):
            return True

    monkeypatch.setattr(author_jobs, 'AuthorRepository', FakeRepo)
    for mode in ('siftra_only', 'legacy_1146'):
        for app_name in ('siftra', 'cirdc-pro'):
            created = []

            def make_store(_cfg, a=app_name, m=mode):
                store = FakeStore(a, mode=m)
                created.append(store)
                return store

            monkeypatch.setattr(author_jobs, 'Store', make_store)
            bridge = object.__new__(author_jobs.Bridge)
            bridge.config = Config(tmp_path, tmp_path / 'state', {})
            bridge.expected_database_id = expected_uuid
            bridge.store = None
            bridge.repo = None
            with bridge.repository() as repo:
                assert isinstance(repo, FakeRepo)
            assert len(created[0].queries) == 2
            assert 'siftra_identity' in created[0].queries[0]
            assert 'cirdc_identity' in created[0].queries[1]

    # Dual identity tables (even if siftra_identity is empty) are rejected cleanly.
    monkeypatch.setattr(author_jobs, 'Store', lambda _cfg: FakeStore('siftra', mode='dual_table'))
    bridge = object.__new__(author_jobs.Bridge)
    bridge.config = Config(tmp_path, tmp_path / 'state', {})
    bridge.expected_database_id = expected_uuid
    bridge.store = None
    bridge.repo = None
    with pytest.raises(AuthorError, match='author_database_identity_ambiguous'):
        with bridge.repository():
            pass

    # Multi-row siftra_identity is rejected cleanly.
    monkeypatch.setattr(author_jobs, 'Store', lambda _cfg: FakeStore('siftra', mode='multi_row'))
    with pytest.raises(AuthorError, match='author_database_identity_mismatch'):
        with bridge.repository():
            pass

    # Mismatched siftra_identity fails cleanly without falling back.
    monkeypatch.setattr(author_jobs, 'Store', lambda _cfg: FakeStore('other-app', mode='siftra_only'))
    with pytest.raises(AuthorError, match='author_database_identity_mismatch'):
        with bridge.repository():
            pass

    # Non-1146 ProgrammingError (including string-only 'Cursor closed') is never swallowed.
    for err_mode in ('permission_denied', 'cursor_closed'):
        monkeypatch.setattr(author_jobs, 'Store', lambda _cfg, m=err_mode: FakeStore('siftra', mode=m))
        with pytest.raises(pymysql.err.ProgrammingError):
            with bridge.repository():
                pass

    class FakeCursor:
        def __init__(self, app_name):
            self._app_name = app_name

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, *args):
            self._last = sql

        def fetchone(self):
            return {'application': self._app_name, 'instance_id': expected_uuid, 'schema_version': 1}

    class FakeDB:
        def __init__(self, app_name):
            self._app_name = app_name

        def cursor(self):
            return FakeCursor(self._app_name)

        def rollback(self):
            pass

        def close(self):
            pass

    for app_name in ('siftra-cnki', 'cirdc-cnki'):
        monkeypatch.setattr(cnki.pymysql, 'connect', lambda **kw: FakeDB(app_name))
        catalog = cnki.Catalog({'mysql': {'database': 'cnki_theses'}, 'database_id': expected_uuid, 'index_path': str(tmp_path / 'idx.db')})
        with catalog.connection() as cur:
            assert cur.fetchone()['application'] == app_name

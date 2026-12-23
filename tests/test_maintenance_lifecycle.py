import asyncio
import importlib.util

import pytest

from siftra.api import invoke
from siftra.cli import parser
from siftra.engine import Service, require_maintenance_scope
from siftra.mcp_server import server
from test_engine import setup as setup, run_id


@pytest.mark.parametrize('module', ['collector', 'cooperation', 'selection', 'monitor'])
def test_historical_modules_are_not_installed(module):
    assert importlib.util.find_spec('siftra.' + module) is None


@pytest.mark.parametrize('command', ['distribute', 'collect', 'apply-collected',
                                      'collector-status', 'collector-watch'])
def test_historical_commands_are_rejected_by_cli_and_api(command, monkeypatch):
    with pytest.raises(SystemExit):
        parser().parse_args([command])
    def unexpected_store(*args, **kwargs):
        raise AssertionError('An unsupported operation must not open the database')
    monkeypatch.setattr('siftra.api.Store', unexpected_store)
    result = invoke(command)
    assert result['status'] == 'error' and result['error_type'] == 'ValueError'


@pytest.mark.parametrize('params', [{'article_list': 'old-selection.txt'},
                                    {'refresh_existing': True},
                                    {'mode': 'distributed_collection'},
                                    {'manifest': 'old-manifest.json'}])
def test_selection_requests_cannot_turn_into_broader_maintenance(params):
    with pytest.raises(ValueError, match='frozen runtime'):
        require_maintenance_scope(params)
    service = Service.__new__(Service)
    with pytest.raises(ValueError, match='frozen runtime'):
        service.plan(params)
    with pytest.raises(ValueError, match='frozen runtime'):
        service.start(params)


def test_mcp_schemas_do_not_advertise_historical_selection():
    tools = asyncio.run(server.list_tools())
    assert {tool.name for tool in tools}.isdisjoint(
        {'prepare_collection', 'collect_shard', 'apply_collection', 'collector_status'})
    for tool in tools:
        assert {'article_list', 'refresh_existing'}.isdisjoint(
            tool.inputSchema.get('properties', {}))


def test_existing_repair_cannot_be_resumed_or_modified_by_maintenance(setup):
    ctx = setup
    job = run_id(ctx, {'mode': 'distributed_collection', 'stage': 'enrich'})
    ctx['store'].set_run(job, status='collecting')
    before = ctx['store'].run(job)
    with pytest.raises(ValueError, match='frozen runtime'):
        ctx['service'].resume(job, workers=4, max_tasks=1)
    after = ctx['store'].run(job)
    assert after['params'] == before['params']
    assert after['status'] == before['status']
    assert ctx['store'].counts(job)['total'] == 0


def test_deferred_catalog_work_does_not_become_completed(setup):
    ctx = setup
    params = {'stage': 'metadata', 'workers': 1, 'skip_import': True,
              'skip_catalog': True, 'cooperative_writes': True}
    job = run_id(ctx, params)
    stats = {key: True for key in ('import_seeded', 'catalog_seeded', 'fetch_seeded',
                                   'early_access_seeded', 'enrich_seeded')}
    ctx['store'].set_run(job, stats=stats)
    ctx['store'].add_tasks(job, 'catalog', [('future', {'kind': 'Journals', 'year': 9999})])
    task = ctx['store'].next_task(job)
    ctx['store'].task_state(task['id'], 'deferred', 'confirmed future absence')
    ctx['service'].work(job)
    assert ctx['store'].run(job)['status'] == 'partial'
    assert ctx['store'].counts(job)['deferred'] == 1


def test_runtime_imports_do_not_depend_on_retired_modules():
    import ast
    import siftra
    from pathlib import Path
    phase = {'collector', 'cooperation', 'selection', 'monitor'}
    for path in Path(siftra.__file__).parent.glob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.level and node.module:
                assert node.module.split('.')[0] not in phase, str(path)


def test_windows_forwarding_keeps_its_private_marker_without_repair_dependency(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from siftra.ssh import SSH
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    replies = iter([False, True])
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): pass
    def connect(*args, **kwargs):
        if not next(replies): raise OSError('not listening yet')
        return Connection()
    monkeypatch.setattr('siftra.ssh.socket.create_connection', connect)
    monkeypatch.setattr('siftra.ssh.subprocess.Popen', lambda *a, **k:
                        SimpleNamespace(pid=12345, poll=lambda: None))
    channel = SSH('fixture-server', {'local_port': 43307})
    channel._windows_forward()
    marker = channel.control.with_suffix('.forward.json')
    assert json.loads(marker.read_text()) == {'target': str(channel.control), 'pid': 12345}
    assert marker.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('workers', [1, 2])
@pytest.mark.parametrize('remaining', [
    {'done': 1, 'pending': 1, 'total': 2, 'exports_pending': 0},
    {'done': 1, 'running': 1, 'total': 2, 'exports_pending': 0},
    {'done': 1, 'total': 1, 'exports_pending': 1},
])
def test_root_engine_work_and_parallel_work_never_mark_unfinished_job_completed(tmp_path, workers, remaining):
    from contextlib import contextmanager
    from siftra.config import Config

    class StubStore:
        def __init__(self):
            self.run_row = {
                'id': 'e' * 32,
                'status': 'queued',
                'params': {'stage': 'enrich', 'skip_import': True, 'skip_catalog': True, 'workers': workers},
                'stats': {'import_seeded': True, 'catalog_seeded': True, 'fetch_seeded': True,
                          'early_access_seeded': True, 'enrich_seeded': True},
                'error': '',
            }
            self.db = self

        def require_schema(self, force=False): pass
        def commit(self): pass
        def rollback(self): pass

        @contextmanager
        def lock(self, role='worker'):
            yield

        def run(self, run_id):
            return {**self.run_row, 'params': dict(self.run_row['params']), 'stats': dict(self.run_row['stats'])}

        def set_run(self, run_id, status=None, stats=None, error=None, pid=None):
            if status is not None:
                self.run_row['status'] = status
            if stats is not None:
                self.run_row['stats'] = dict(stats)
            if error is not None:
                self.run_row['error'] = error

        def execute(self, sql, params=()):
            return []

        def next_task(self, run_id, kinds=None):
            return None

        def counts(self, run_id):
            return dict(remaining)

    store = StubStore()
    service = Service(Config(tmp_path, tmp_path / 'state'), store=store, provider=object())
    service.work('e' * 32)
    assert store.run_row['status'] == 'blocked'
    assert store.run_row['status'] != 'completed'
    assert 'unfinished_work' in store.run_row['error']

import json
import os
from pathlib import Path
import uuid
import pytest
from siftra.config import Config
from siftra.engine import Service
from siftra.store import Store
from siftra.provider import UpstreamError


@pytest.fixture
def setup(tmp_path):
    if os.environ.get('CIRDC_INTEGRATION') != '1':
        pytest.skip('Set CIRDC_INTEGRATION=1 for the configured dedicated database')
    current = Config.load()
    c = Config(tmp_path / 'collection', tmp_path / 'state', current.mysql)
    c.data_root.mkdir()
    s = Store(c)
    # Connection-local tables isolate fixtures from the existing metadata corpus and jobs.
    for table in ['schema_migrations', 'venues', 'papers', 'paper_files', 'manifests',
                  'sync_cursors', 'runs', 'tasks', 'exports', 'web_settings', 'web_index_queue']:
        definition = s.execute('SHOW CREATE TABLE ' + table)[0]['Create Table']
        s.execute(definition.replace('CREATE TABLE', 'CREATE TEMPORARY TABLE', 1))
    s.migrate()
    token = str(int(uuid.uuid4().hex[:12], 16))
    numbers = ['99000000' + token + str(i) for i in range(2)]
    publication = '88000000' + token
    relative = f'articleInfo/Journals/{publication}/2026.json'
    path = c.destination(relative)
    path.parent.mkdir(parents=True)
    rows = [{'articleNumber': n, 'doi': '', 'abstract': '', 'keywords': {},
             'articleTitle': 'Synthetic metadata fixture'} for n in numbers]
    path.write_text(json.dumps(rows))
    index = c.data_root / 'publicationInfo';index.mkdir()
    (index / 'all_journals.json').write_text(json.dumps({publication: {'title': 'Synthetic venue',
                                                                 'start_year': '2026', 'end_year': 'Present'}}))
    (index / 'all_conferences.json').write_text('{}')
    service = Service(c, store=s)
    context = {'config': c, 'store': s, 'service': service, 'rows': rows,
               'numbers': numbers, 'relative': relative, 'publication': publication, 'runs': []}
    yield context
    # Remove only the synthetic rows and jobs created by this fixture.
    for run in context['runs']:
        for table in ['tasks', 'exports']:
            s.execute('DELETE FROM ' + table + ' WHERE run_id=%s', (run,))
        s.execute('DELETE FROM runs WHERE id=%s', (run,))
    for n in numbers:
        s.execute('DELETE FROM paper_files WHERE number=%s', (n,))
        s.execute('DELETE FROM papers WHERE number=%s', (n,))
    s.execute('DELETE FROM manifests WHERE path=%s', (relative,))
    s.execute('DELETE FROM sync_cursors WHERE path=%s', (relative,))
    s.execute('DELETE FROM venues WHERE number=%s', (publication,))
    s.db.commit()
    s.close()


def run_id(ctx, params=None):
    n = ctx['store'].create_run(params or {})
    ctx['runs'].append(n)
    return n


def test_reimport_is_idempotent_and_empty_doi_not_identity(setup):
    c = setup
    stats = {}
    c['service']._import({'path': c['relative']}, stats)
    c['service']._import({'path': c['relative']}, stats)
    assert stats == {'files_imported': 1, 'records_imported': 2, 'files_skipped': 1}
    assert all(c['store'].paper(n) for n in c['numbers'])


def test_empty_existing_fields_are_scheduled(setup):
    c = setup
    c['service']._import({'path': c['relative']}, {})
    n = run_id(c)
    c['service']._seed_enrich(n, {}, {})
    assert c['store'].counts(n)['pending'] == 2


def test_confirmed_absence_is_not_requeued(setup):
    c = setup
    c['service']._import({'path': c['relative']}, {})
    for n in c['numbers']:
        c['store'].update_document({'articleNumber': n}, {'abstract': 'no_data', 'keywords': 'no_data'})
    c['store'].db.commit()
    n = run_id(c)
    c['service']._seed_enrich(n, {}, {})
    assert c['store'].counts(n)['total'] == 0


def test_missing_page_preserves_old_snapshot(setup):
    c = setup
    n = run_id(c)
    old = c['config'].destination(c['relative']).read_bytes()
    class BadSource:
        def search_all(self, *args):
            raise UpstreamError('coverage_incomplete', 'missing page')
    c['service'].provider = BadSource()
    with pytest.raises(UpstreamError):
        c['service']._fetch(n, {'number': c['publication'], 'year': 2026, 'path': c['relative']}, {})
    assert c['config'].destination(c['relative']).read_bytes() == old
    assert c['store'].counts(n)['exports_pending'] == 0


def test_export_failure_recovers_without_losing_database_progress(setup, monkeypatch):
    c = setup
    n = run_id(c)
    values = [{**r, 'abstract': 'Updated'} for r in c['rows']]
    c['store'].upsert_records(values, c['relative'])
    c['store'].stage_export(n, c['relative'], values)
    c['store'].db.commit()
    old = c['config'].destination(c['relative']).read_bytes()
    import siftra.engine as module
    real_write = module.atomic_write
    monkeypatch.setattr(module, 'atomic_write', lambda *a: (_ for _ in ()).throw(OSError('disk unavailable')))
    with pytest.raises(OSError):
        c['service'].flush_exports(n)
    assert c['store'].paper(c['numbers'][0])['record']['abstract'] == 'Updated'
    assert c['config'].destination(c['relative']).read_bytes() == old
    assert c['store'].counts(n)['exports_pending'] == 1
    monkeypatch.setattr(module, 'atomic_write', real_write)
    c['service'].flush_exports(n)
    assert c['store'].counts(n)['exports_pending'] == 0
    assert json.loads(c['config'].destination(c['relative']).read_text())[0]['abstract'] == 'Updated'
    assert (c['config'].state_dir / 'backups' / n / c['relative']).read_bytes() == old


def test_database_rollback_cannot_publish_staged_content(setup):
    c = setup
    n = run_id(c)
    old = c['config'].destination(c['relative']).read_bytes()
    c['store'].stage_export(n, c['relative'], [])
    c['store'].db.rollback()
    c['service'].flush_exports(n)
    assert c['config'].destination(c['relative']).read_bytes() == old


def test_two_agent_connections_share_one_worker_lock(setup):
    c = setup
    other = Store(c['config'])
    try:
        with c['store'].lock():
            with pytest.raises(RuntimeError, match='Another'):
                with other.lock():
                    pass
    finally:
        other.close()


def test_same_scope_reuses_queued_job(setup, monkeypatch):
    c = setup
    monkeypatch.setattr(c['service'], '_spawn', lambda *args: None)
    first = c['service'].start({'publication': c['publication']})
    c['runs'].append(first['run_id'])
    second = c['service'].start({'publication': c['publication']})
    assert second['reused'] is True
    assert first['run_id'] == second['run_id']
    with pytest.raises(RuntimeError, match='different update scope'):
        c['service'].start({'publication': '999999'})


def test_pause_resume_and_enrichment_preserve_progress(setup):
    c = setup
    class Source:
        def document(self, number):
            return {'articleNumber': number, 'abstract': 'Verified', 'keywords': {'Author Keywords': ['x']}}, {
                'abstract': 'complete', 'keywords': 'complete'}
    c['service'].provider = Source()
    n = run_id(c, {'stage': 'enrich', 'max_tasks': 1})
    c['service'].work(n)
    assert c['store'].run(n)['status'] == 'paused'
    for _ in range(4):
        if c['store'].run(n)['status'] == 'completed':
            break
        c['service'].resume(n, foreground=True)
    assert c['store'].run(n)['status'] == 'completed'
    assert c['store'].counts(n)['done'] == 3
    assert all(c['store'].paper(x)['keywords_state'] == 'complete' for x in c['numbers'])


def test_interrupted_running_task_is_recovered(setup):
    c = setup
    n = run_id(c, {'stage': 'catalog', 'skip_catalog': True})
    c['store'].add_tasks(n, 'import', [(c['relative'], {'path': c['relative']})])
    task = c['store'].next_task(n)
    c['store'].task_state(task['id'], 'running')
    c['service'].resume(n, foreground=True)
    assert c['store'].counts(n)['done'] == 1


def test_metadata_updates_preserve_reserved_pdf_annotations(setup):
    ctx=setup;store=ctx['store'];record=ctx['rows'][0];number=record['articleNumber']
    store.upsert_records([record]);store.db.commit()
    assert store.paper(number)['has_pdf'] is None and store.paper(number)['pdf_path'] is None
    relative='Journals/4/2025/'+number+'.pdf'
    store.execute('UPDATE papers SET has_pdf=1,pdf_path=%s WHERE number=%s',(relative,number));store.db.commit()
    store.upsert_records([{**record,'abstract':'New source abstract','has_pdf':False,'pdf_path':'ignored-public-json'}]);store.db.commit()
    updated=store.paper(number)
    assert updated['has_pdf']==1 and updated['pdf_path']==relative
    assert 'has_pdf' not in updated['record'] and 'pdf_path' not in updated['record']


def test_store_counts_counts_both_dirty_and_pending_exports():
    queries = []
    class StubStore(Store):
        def __init__(self):
            pass
        def execute(self, sql, params=()):
            queries.append(sql)
            if 'FROM tasks' in sql:
                return [{'status': 'done', 'n': 2}, {'status': 'pending', 'n': 1}]
            return [{'n': 3}]
    result = StubStore().counts('a' * 32)
    assert result == {'done': 2, 'pending': 1, 'total': 3, 'exports_pending': 3}
    assert any("status IN ('dirty','pending')" in q for q in queries)


def test_work_never_marks_completed_when_midrun_unsupported_task_or_pending_export_exists():
    from contextlib import contextmanager
    from types import SimpleNamespace
    from siftra.engine import IncompatibleJobError

    class MidRunStore:
        def __init__(self, inject_kind=None, inject_dirty=False, leftover_pending_export=False):
            self.inject_kind = inject_kind
            self.inject_dirty = inject_dirty
            self.leftover_pending_export = leftover_pending_export
            self.stage_reached = False
            self.run_row = {'id': 'f' * 32, 'status': 'queued',
                            'params': {'stage': 'catalog', 'skip_import': True, 'skip_catalog': True},
                            'stats': {'import_seeded': True, 'catalog_seeded': True,
                                      'fetch_seeded': True, 'enrich_seeded': True},
                            'error': '', 'pid': None}
            self.db = self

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
                if status == 'running':
                    self.stage_reached = True
            if stats is not None:
                self.run_row['stats'] = dict(stats)
            if error is not None:
                self.run_row['error'] = error

        def next_task(self, run_id, kinds=None):
            return None

        def execute(self, sql, params=()):
            if 'SELECT DISTINCT kind FROM tasks' in sql:
                return [{'kind': self.inject_kind}] if (self.stage_reached and self.inject_kind) else []
            if "status='dirty'" in sql:
                return [{'n': 1 if (self.stage_reached and self.inject_dirty) else 0}]
            return []

        def counts(self, run_id):
            return {
                'done': 1,
                'pending': 1 if (self.stage_reached and self.inject_kind) else 0,
                'total': 2 if (self.stage_reached and self.inject_kind) else 1,
                'exports_pending': 1 if (self.stage_reached and (self.inject_dirty or self.leftover_pending_export)) else 0,
            }

    for kwargs in [{'inject_kind': 'early_access'}, {'inject_dirty': True}]:
        st = MidRunStore(**kwargs)
        svc = Service(SimpleNamespace(web={}), store=st, provider=object())
        with pytest.raises(IncompatibleJobError):
            svc.work('f' * 32)
        assert st.run_row['status'] == 'blocked'
        assert st.run_row['status'] != 'completed'

    st_pending = MidRunStore(leftover_pending_export=True)
    svc_pending = Service(SimpleNamespace(web={}), store=st_pending, provider=object())
    svc_pending.work('f' * 32)
    assert st_pending.run_row['status'] == 'blocked'
    assert 'unfinished_work' in st_pending.run_row['error']


def test_integration_early_access_pending_rejected_without_mutation(setup):
    from siftra.engine import IncompatibleJobError
    ctx = setup
    job = run_id(ctx, {'stage': 'metadata', 'skip_import': True, 'skip_catalog': True})
    ctx['store'].set_run(job, status='paused')
    ctx['store'].add_tasks(job, 'early_access', [(ctx['numbers'][0], {'number': ctx['numbers'][0]})])
    with pytest.raises(IncompatibleJobError) as exc:
        ctx['service'].resume(job, foreground=True)
    assert exc.value.code == 'unsupported_task_kinds'
    assert ctx['store'].run(job)['status'] == 'paused'
    rows = ctx['store'].execute('SELECT status FROM tasks WHERE run_id=%s AND kind=%s', (job, 'early_access'))
    assert [r['status'] for r in rows] == ['pending']

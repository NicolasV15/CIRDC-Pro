"""Standalone unit tests for core engine, store, optional schema cache, and basic_worker fixes."""
from contextlib import nullcontext
from datetime import datetime
import json
from unittest.mock import Mock

import pytest

from siftra import basic_worker, citations, early_access, patent_citations, references
from siftra.config import Config
from siftra.engine import Service
from siftra.store import Store


def test_seed_fetch_prefetches_sync_cursors_once_and_skips_historic_checked(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 6, 1, tzinfo=tz)

    monkeypatch.setattr('siftra.engine.datetime', Clock)
    config = Config(tmp_path, tmp_path / 'state')
    queries = []
    added = []

    store = Mock()
    store.execute.side_effect = lambda sql, params=(): (
        queries.append((sql, params)) or [{'path': 'articleInfo/Journals/10/2020.json'},
                                          {'path': 'articleInfo/Conferences/20/2001.json'}]
    )
    store.add_tasks.side_effect = lambda run_id, kind, items: added.extend((kind, k) for k, _ in items)

    service = Service(config, store=store, provider=Mock())
    service.indexes = lambda: {
        'Journals': {'10': {'start_year': '2020', 'end_year': '2026'}},
        'Conferences': {'20': {'titleHistory': [
            {'publicationNumber': '2001', 'year': '2020'},
            {'publicationNumber': '2002', 'year': '2025'},
        ]}},
    }
    service._seed_fetch('run-1', {'stage': 'metadata'}, {})
    assert len(queries) == 1
    assert 'FROM sync_cursors WHERE checked_at > CURRENT_TIMESTAMP - INTERVAL 7 DAY' in queries[0][0]
    keys = {key for _, key in added}
    assert 'articleInfo/Journals/10/2020.json' not in keys
    assert 'articleInfo/Journals/10/2025.json' in keys
    assert 'articleInfo/Conferences/20/2001.json' not in keys
    assert 'articleInfo/Conferences/20/2002.json' in keys

    queries.clear()
    service._seed_fetch('run-2', {'stage': 'metadata', 'publication': '10'}, {})
    assert len(queries) == 1
    assert queries[0][1] == ('articleInfo/%/10/%',)

    queries.clear()
    service._seed_fetch('run-3', {'stage': 'metadata', 'verify_all': True}, {})
    assert queries == []


def test_enrich_guards_missing_paper_and_non_dict_snapshot_rows(tmp_path):
    config = Config(tmp_path, tmp_path / 'state')
    relative = 'articleInfo/Journals/10/2026.json'
    path = config.destination(relative)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(['corrupt-row', None, {'articleNumber': '42', 'articleTitle': 'Paper'}]))

    store = Mock()
    store.paper.return_value = None
    service = Service(config, store=store, provider=Mock())
    with pytest.raises(ValueError, match='Selected paper is absent from the database'):
        service._enrich('run-1', {'number': '42'}, {})

    staged = []
    marked = []
    store.paper.return_value = {'number': '42', 'abstract_state': 'pending', 'keywords_state': 'pending'}
    store.execute.return_value = [{'path': relative}]
    store.mark_export_dirty.side_effect = lambda run_id, rel: marked.append((run_id, rel))
    store.stage_export.side_effect = lambda run_id, rel, values: staged.append((rel, values))
    service._enrich(
        'run-1',
        {'number': '42'},
        {},
        document=({'articleNumber': '42', 'abstract': 'Full text', 'keywords': {}},
                  {'abstract': 'complete', 'keywords': 'no_data'}),
    )
    assert marked == [('run-1', relative)]
    assert staged == []
    assert service._export_updates == 1

    # flush_exports reads snapshot, preserves non-dict rows, and merges completed enrich updates
    def flush_execute(sql, params=()):
        if "FROM exports WHERE run_id=%s AND status='dirty'" in sql:
            return [{'path': relative}]
        if 'FROM papers p JOIN paper_files f' in sql:
            assert "t.status='done'" in sql
            return [{'number': '42', 'data': json.dumps({'articleNumber': '42', 'abstract': 'Full text'}), 'kind': 'enrich'}]
        return []

    store.execute.side_effect = flush_execute
    service.flush_exports('run-1', force=True)
    assert len(staged) == 1
    assert staged[0][1][0] == 'corrupt-row'
    assert staged[0][1][2]['abstract'] == 'Full text'


def test_parallel_work_marks_missing_paper_failed_without_http(tmp_path):
    config = Config(tmp_path, tmp_path / 'state')
    tasks = [{'id': 7, 'kind': 'enrich', 'task_key': '99', 'payload': {'number': '99'}}]
    states = []
    http_calls = []

    store = Mock()
    store.next_task.side_effect = lambda run_id, kinds=None: (
        tasks.pop(0) if kinds == ['enrich'] and tasks else None
    )
    store.paper.return_value = None
    store.task_state.side_effect = lambda task_id, status, error=None: states.append((task_id, status, error))
    store.counts.return_value = {'failed': 1, 'total': 1, 'exports_pending': 0}
    store.execute.return_value = []

    provider = Mock()
    provider.document.side_effect = lambda number: http_calls.append(number)
    service = Service(config, store=store, provider=provider)
    service._parallel_work(
        'run-1',
        {'stage': 'enrich'},
        {'fetch_seeded': True, 'early_access_seeded': True, 'enrich_seeded': True},
        [False],
        workers=2,
    )
    assert http_calls == []
    assert any(status == 'failed' and 'Selected paper is absent' in (error or '') for _, status, error in states)


def test_store_update_document_single_write_and_single_index_changed():
    store = Store.__new__(Store)
    executed = []
    indexed = []
    saved = {'articleNumber': '101', 'articleTitle': 'Existing', 'abstract': '', 'keywords': {}}

    def fake_execute(sql, params=()):
        executed.append((sql, params))
        if sql.startswith('SELECT data FROM papers'):
            return [{'data': json.dumps(saved)}]
        return []

    store.execute = fake_execute
    store.index_changed = lambda numbers: indexed.append(list(numbers))

    short_ellipsis = 'v' * 400 + '...'
    store.update_document(
        {'articleNumber': '101', 'abstract': short_ellipsis, 'keywords': {}},
        {'abstract': 'complete', 'keywords': 'no_data'},
    )
    writes = [(sql, params) for sql, params in executed if sql.startswith('INSERT INTO papers')]
    assert len(executed) == 2
    assert len(writes) == 1
    assert writes[0][1][2:] == ('complete', 'no_data')
    assert json.loads(writes[0][1][1])['articleTitle'] == 'Existing'
    assert indexed == [['101']]

    # Existing complete abstract is preserved even if incoming states say no_data
    saved['abstract'] = 'Already complete abstract'
    executed.clear()
    indexed.clear()
    store.update_document({'articleNumber': '101', 'abstract': ''}, {'abstract': 'no_data', 'keywords': 'no_data'})
    writes = [(sql, params) for sql, params in executed if sql.startswith('INSERT INTO papers')]
    assert writes[0][1][2:] == ('complete', 'no_data')
    assert json.loads(writes[0][1][1])['abstract'] == 'Already complete abstract'
    assert indexed == [['101']]


def test_optional_schema_cache_and_ddl_invalidation():
    class FakeCursor:
        def __init__(self, log):
            self.log = log

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def execute(self, sql, params=()):
            self.log.append(sql)

        def fetchall(self):
            return []

    class FakeDB:
        def __init__(self, log):
            self.log = log

        def cursor(self):
            return FakeCursor(self.log)

    log = []
    store = Store.__new__(Store)
    store._schema_report = {'compatible': True}
    store._optional_schemas = {}
    store._initializing = False
    store.db = FakeDB(log)

    for module in (citations, references, patent_citations):
        store._optional_schemas[module.__name__] = True
        assert module.check(store) is True
        module.require(store)
    assert citations.available(store) is True
    assert log == []

    # force=True bypasses the cache
    assert citations.check(store, force=True) is False
    assert len(log) == 1

    # DDL clears _optional_schemas
    store._optional_schemas[citations.__name__] = True
    store._optional_schemas[references.__name__] = True
    store.execute('DROP TABLE IF EXISTS dummy_optional_check')
    assert store._optional_schemas == {}
    assert store._schema_report is None


def test_basic_worker_unlinks_corrupt_cache_and_uses_completion_outcome(tmp_path):
    config = Config(tmp_path, tmp_path / 'state')
    run_id = 'run-basic-1'
    cache_dir = config.state_dir / 'basic-network-cache' / run_id
    cache_dir.mkdir(parents=True)
    corrupt = cache_dir / '1.json'
    corrupt.write_text('{not valid json', encoding='utf-8')

    tasks = [{'id': 1, 'kind': 'fetch', 'task_key': 'p', 'payload': {'number': '10', 'year': 2026, 'path': 'articleInfo/Journals/10/2026.json'}}]
    run_updates = []
    task_states = []

    store = Mock()
    store.run.return_value = {
        'id': run_id,
        'params': {'stage': 'metadata', 'skip_import': True, 'workers': 1},
        'stats': {'import_seeded': True, 'catalog_seeded': True, 'fetch_seeded': True, 'early_access_seeded': True},
    }
    store.lock.side_effect = lambda role='worker': nullcontext()
    store.next_task.side_effect = lambda rid, kinds=None: (
        tasks.pop(0) if kinds == ['fetch'] and tasks else None
    )
    store.task_state.side_effect = lambda tid, st, err=None: task_states.append((tid, st, err))
    store.counts.return_value = {'failed': 1, 'exports_pending': 2, 'total': 1}
    store.set_run.side_effect = lambda rid, **kw: run_updates.append(kw)
    store.execute.return_value = []

    service = Service(config, store=store, provider=Mock())
    service._seed = lambda *a, **k: None
    service._seed_fetch = lambda *a, **k: None
    service._seed_early_access = lambda *a, **k: None
    service.flush_exports = lambda *a, **k: None

    basic_worker.work_metadata(service, run_id)

    assert not corrupt.exists()
    assert any(st == 'failed' for _, st, _ in task_states)
    final = [u for u in run_updates if 'status' in u][-1]
    assert final['status'] == 'blocked'
    assert 'unfinished_work' in final['error']


def test_early_access_seed_uses_paper_files_join_when_filtered_and_cursor_when_unfiltered(tmp_path):
    config = Config(tmp_path, tmp_path / 'state')
    queries = []
    added = []

    store = Mock()
    service = Service(config, store=store, provider=Mock())
    service.indexes = lambda: {
        'Journals': {'10': {'start_year': '2020', 'end_year': '2026'}},
        'Conferences': {
            '10': {'titleHistory': [{'publicationNumber': '501', 'year': '2026'}]},
            '20': {'titleHistory': [{'publicationNumber': '601', 'year': '2026'}]},
        },
    }

    # Filtered by publication + year: drives from paper_files with DISTINCT + STRAIGHT_JOIN + pagination
    pages = [[{'number': '100'}, {'number': '200'}], [{'number': '300'}], []]

    def fake_execute(sql, params=()):
        queries.append((sql, params))
        return pages.pop(0)

    store.execute.side_effect = fake_execute
    store.add_tasks.side_effect = lambda run_id, kind, items: added.extend((kind, k) for k, _ in items)

    stats = {}
    early_access.seed(service, 'run-1', {'stage': 'metadata', 'early_access_refresh': True,
                                         'publication': '10', 'year': 2026}, stats)
    assert stats['early_access_seeded'] is True
    assert [k for _, k in added] == ['100', '200', '300']
    assert len(queries) == 3
    assert 'SELECT DISTINCT p.number FROM paper_files f STRAIGHT_JOIN papers p ON p.number=f.number' in queries[0][0]
    assert 'ORDER BY p.number LIMIT 500' in queries[0][0]
    assert queries[0][1] == (
        'articleInfo/Journals/10/2026.json',
        'articleInfo/Conferences/10/501.json',
        '', '%early access%', 'PP',
    )
    assert queries[1][1][2] == '200'
    assert queries[2][1][2] == '300'

    # Filtered by year only: LIKE for journals + IN for conferences
    queries.clear()
    pages[:] = [[]]
    early_access.seed(service, 'run-2', {'stage': 'all', 'early_access_refresh': True, 'year': 2026}, {})
    assert len(queries) == 1
    assert 'FROM paper_files f STRAIGHT_JOIN papers p' in queries[0][0]
    assert queries[0][1][0] == 'articleInfo/Journals/%/2026.json'
    assert 'articleInfo/Conferences/10/501.json' in queries[0][1]
    assert 'articleInfo/Conferences/20/601.json' in queries[0][1]

    # Unfiltered: preserves original papers cursor scan without paper_files join
    queries.clear()
    pages[:] = [[{'number': '7'}], []]
    early_access.seed(service, 'run-3', {'stage': 'metadata', 'early_access_refresh': True}, {})
    assert len(queries) == 2
    assert queries[0][0].startswith('SELECT p.number FROM papers p WHERE p.number>%s')
    assert 'paper_files' not in queries[0][0]
    assert queries[0][1] == ('', '%early access%', 'PP')

    # scope_condition remains backward-compatible
    clause, vals = early_access.scope_condition(service, {'publication': '10'})
    assert clause.startswith(' AND EXISTS (SELECT 1 FROM paper_files f WHERE f.number=p.number')
    assert vals == ['articleInfo/Journals/10/%', 'articleInfo/Conferences/10/%']


def test_enrich_batches_dirty_exports_and_skips_empty_export_scans(tmp_path):
    config = Config(tmp_path, tmp_path / 'state')
    relative = 'articleInfo/Journals/10/2026.json'
    path = config.destination(relative)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([
        {'articleNumber': '1', 'articleTitle': 'P1'},
        {'articleNumber': '2', 'articleTitle': 'P2'},
    ]))

    tasks = [
        {'id': 1, 'kind': 'enrich', 'task_key': '1', 'payload': {'number': '1'}},
        {'id': 2, 'kind': 'enrich', 'task_key': '2', 'payload': {'number': '2'}},
    ]
    export_queries = []
    dirty_marks = []
    events = []

    def fake_execute(sql, params=()):
        if 'FROM exports' in sql:
            export_queries.append((sql, params))
            if 'SELECT DISTINCT status FROM exports' in sql:
                return []
            if "status='dirty'" in sql:
                return [{'path': relative}] if dirty_marks else []
            if "status='pending'" in sql:
                return []
        if sql.startswith('SELECT path FROM paper_files'):
            return [{'path': relative}]
        if 'FROM papers p JOIN paper_files f' in sql:
            assert "t.status='done'" in sql
            events.append('dirty_merge')
            return [
                {'number': '1', 'data': json.dumps({'articleNumber': '1', 'abstract': 'A1'}), 'kind': 'enrich'},
                {'number': '2', 'data': json.dumps({'articleNumber': '2', 'abstract': 'A2'}), 'kind': 'enrich'},
            ]
        return []

    store = Mock()
    store.run.return_value = {
        'id': 'run-e1',
        'params': {'stage': 'enrich', 'skip_import': True, 'skip_catalog': True, 'workers': 1},
        'stats': {'import_seeded': True, 'catalog_seeded': True, 'fetch_seeded': True,
                  'early_access_seeded': True, 'enrich_seeded': True},
    }
    store.lock.side_effect = lambda role='worker': nullcontext()
    store.next_task.side_effect = lambda rid, kinds=None: (
        tasks.pop(0) if kinds == ['enrich'] and tasks else None
    )
    store.paper.side_effect = lambda number: {
        'number': number, 'abstract_state': 'pending', 'keywords_state': 'pending',
    }
    store.execute.side_effect = fake_execute
    store.mark_export_dirty.side_effect = lambda rid, rel: dirty_marks.append((rid, rel))
    store.task_state.side_effect = lambda tid, st, err=None, **kw: events.append((tid, st))
    store.counts.return_value = {'done': 2, 'total': 2, 'exports_pending': 0}

    provider = Mock()
    provider.document.side_effect = lambda number: (
        {'articleNumber': number, 'abstract': f'A{number}', 'keywords': {}},
        {'abstract': 'complete', 'keywords': 'no_data'},
    )

    service = Service(config, store=store, provider=provider)
    service.work('run-e1')

    # Only 1 initial check + 1 final dirty query + 1 final pending query (not 2 per task)
    assert len(dirty_marks) == 2
    init_qs = [q for q, _ in export_queries if 'SELECT DISTINCT status FROM exports' in q]
    dirty_qs = [q for q, _ in export_queries if "status='dirty'" in q]
    pending_qs = [q for q, _ in export_queries if "status='pending'" in q]
    assert len(init_qs) == 1
    assert len(dirty_qs) == 1
    assert len(pending_qs) == 1
    # Both tasks marked done before the batched dirty merge ran
    assert events.index((1, 'done')) < events.index('dirty_merge')
    assert events.index((2, 'done')) < events.index('dirty_merge')
    assert service._exports_tracked_run is None

    # Verify 50-update threshold triggers dirty flush even with force=False
    export_queries.clear()
    service._exports_tracked_run = 'run-e2'
    service._has_dirty_exports = True
    service._has_pending_exports = False
    service._export_updates = 49
    service.flush_exports('run-e2', force=False)
    assert export_queries == []
    service._export_updates = 50
    service.flush_exports('run-e2', force=False)
    assert any("status='dirty'" in q for q, _ in export_queries)
    assert service._has_dirty_exports is False
    assert service._export_updates == 0


def test_flush_exports_enrich_projects_only_document_fields_and_recovers_interrupted_task(tmp_path):
    config = Config(tmp_path, tmp_path / 'state')
    relative = 'articleInfo/Journals/10/2026.json'
    path = config.destination(relative)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([
        {'articleNumber': '1', 'articleTitle': 'P1', 'volume': 'PP'},
    ]))
    staged = []

    def fake_execute(sql, params=()):
        if "FROM exports WHERE run_id=%s AND status='dirty'" in sql:
            return [{'path': relative}]
        if "FROM exports WHERE run_id=%s AND status='pending'" in sql:
            return []
        if 'FROM papers p JOIN paper_files f' in sql:
            assert "p.abstract_state IN ('complete','no_data')" in sql
            return [{
                'number': '1',
                'data': json.dumps({
                    'articleNumber': '1',
                    'volume': '9',
                    'abstract': 'Recovered Abstract',
                    'keywords': {'IEEE Keywords': ['ADC']},
                }),
                'kind': 'enrich',
            }]
        return []

    store = Mock()
    store.execute.side_effect = fake_execute
    store.stage_export.side_effect = lambda rid, rel, rows: staged.append((rid, rel, rows))
    service = Service(config, store=store, provider=Mock())
    service.flush_exports('run-recover', force=True)

    assert len(staged) == 1
    merged = staged[0][2][0]
    assert merged['abstract'] == 'Recovered Abstract'
    assert merged['keywords'] == {'IEEE Keywords': ['ADC']}
    assert merged['volume'] == 'PP'


def test_reconcile_enrichment_short_circuits_and_uses_indexed_run_lookup(tmp_path):
    config = Config(tmp_path, tmp_path / 'state')
    queries = []
    flushed = []
    runs_rows = []
    dirty_rows = []

    def fake_execute(sql, params=()):
        queries.append((sql, params))
        if 'FROM runs' in sql:
            return list(runs_rows)
        if 'FROM exports' in sql:
            return list(dirty_rows)
        return []

    store = Mock()
    store.execute.side_effect = fake_execute
    service = Service(config, store=store, provider=Mock())
    service.flush_exports = lambda rid, force=True: flushed.append(rid)

    # 1. No non-completed enrich runs: 1 tiny runs query, 0 exports queries
    assert basic_worker.reconcile_enrichment(service, 'own', force=False, interval=60.0) == 0
    assert len(queries) == 1
    assert 'FROM runs' in queries[0][0]
    assert not any('FROM exports' in q for q, _ in queries)

    # Second call within interval short-circuits with 0 SQL queries
    queries.clear()
    assert basic_worker.reconcile_enrichment(service, 'own', force=False, interval=60.0) == 0
    assert queries == []

    # 2. Inactive paused enrich run: checked once via run_id IN (...), then skipped as clean_inactive
    runs_rows[:] = [{'id': 'paused-1', 'status': 'paused', 'params': json.dumps({'stage': 'enrich'})}]
    dirty_rows[:] = [{'run_id': 'paused-1'}]
    queries.clear()
    assert basic_worker.reconcile_enrichment(service, 'own', force=False, interval=0.0) == 1
    assert flushed == ['paused-1']
    assert any('WHERE run_id IN (%s)' in q for q, _ in queries)

    # After interval expires, clean_inactive run is not scanned in exports again
    queries.clear()
    flushed.clear()
    assert basic_worker.reconcile_enrichment(service, 'own', force=False, interval=0.0) == 0
    assert len(queries) == 1 and 'FROM runs' in queries[0][0]
    assert flushed == []

    # 3. Active collecting enrich run: once discovered, subsequent calls check without throttling
    runs_rows[:] = [{'id': 'active-1', 'status': 'collecting', 'params': json.dumps({'stage': 'enrich'})}]
    dirty_rows[:] = [{'run_id': 'active-1'}]
    queries.clear()
    assert basic_worker.reconcile_enrichment(service, 'own', force=False, interval=0.0) == 1
    assert flushed == ['active-1']
    queries.clear()
    flushed.clear()
    assert basic_worker.reconcile_enrichment(service, 'own', force=False, interval=60.0) == 1
    assert flushed == ['active-1']
    assert any('WHERE run_id IN (%s)' in q for q, _ in queries)

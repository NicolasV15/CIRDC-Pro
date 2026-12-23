"""Failure-boundary tests using isolated SQLite files and scripted source sessions."""
import copy
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pymysql
import pytest

from siftra import cli
from siftra.config import Config
from siftra.web import authors, fulltext, index, settings

SECRET = 'fixture-sensitive-sql-config-connection-value'


def busy(code=sqlite3.SQLITE_BUSY):
    error = sqlite3.OperationalError(SECRET)
    error.sqlite_errorcode = code
    return error


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(settings, 'RETRY_DELAYS', (0, 0, 0))


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv('SIFTRA_WEB_STATE', str(tmp_path / 'web'))
    return Config(tmp_path, tmp_path / 'state', {})


def paper(title='Oldtoken'):
    return {'number': '101', 'data': {'articleTitle': title},
            'abstract_state': 'pending', 'keywords_state': 'pending'}


class SourceSessions:
    """Model session snapshots and uncertain ACK commits, with no real DB target."""
    def __init__(self):
        self.events = [{'number': '101', 'token': 'old'}]
        self.rows = [paper()]
        self.sessions = []
        self.disconnect_reads = 0
        self.disconnect_acks = 0
        self.disconnect_commits = 0
        self.after_queue = lambda: None
        self.before_ack = lambda: None
        self.broken_cleanup = False

    def open(self, config):
        owner = self

        class Session:
            def __init__(self):
                self.config, self.db = config, self
                self.closed, self.snapshot, self.acks = False, None, None
                self.queries = []

            def execute(self, sql, params=()):
                self.queries.append(sql)
                if sql.startswith('SET TRANSACTION'):
                    return []
                if sql.startswith('START TRANSACTION'):
                    self.snapshot = copy.deepcopy((owner.events, owner.rows))
                    return []
                assert self.snapshot is not None
                if 'web_index_queue' in sql:
                    owner.after_queue()
                    return self.snapshot[0]
                if owner.disconnect_reads:
                    owner.disconnect_reads -= 1
                    raise pymysql.OperationalError(2013, SECRET)
                return self.snapshot[1]

            def many(self, sql, params):
                assert 'WHERE number=%s AND token=%s' in sql
                assert all(s.closed for s in owner.sessions if s is not self)
                owner.before_ack()
                if owner.disconnect_acks:
                    owner.disconnect_acks -= 1
                    raise pymysql.OperationalError(2006, SECRET)
                self.acks = params

            def commit(self):
                if self.acks is not None:
                    owner.events = [e for e in owner.events if (e['number'], e['token']) not in self.acks]
                    if owner.disconnect_commits:
                        owner.disconnect_commits -= 1
                        raise pymysql.OperationalError(2013, SECRET)

            def rollback(self):
                if owner.broken_cleanup:
                    raise RuntimeError('cleanup-failure')

            def close(self):
                self.closed = True
                if owner.broken_cleanup:
                    raise RuntimeError('close-failure')

        session = Session()
        self.sessions.append(session)
        return session


def source(monkeypatch):
    import siftra.store
    value = SourceSessions()
    monkeypatch.setattr(siftra.store, 'Store', value.open)
    return value


def test_queue_read_disconnect_replays_one_snapshot_and_preserves_new_token(site, monkeypatch):
    src = source(monkeypatch)
    src.disconnect_reads = 1

    def update_source():
        src.events = [{'number': '101', 'token': 'new'}]
        src.rows = [paper('Newtoken')]
        src.after_queue = lambda: None
    # First read fails; the next snapshot sees new. A concurrent third version
    # arrives after its queue read and must survive this acknowledgement.
    def third_version():
        update_source()
        src.after_queue = lambda: (setattr(src, 'events', [{'number': '101', 'token': 'newest'}]),
                                  setattr(src, 'rows', [paper('Newesttoken')]))
    src.after_queue = third_version
    with closing(settings.connect('search.sqlite')) as db:
        index.initialize(db)
        original = index.put_rows
        def put(rows_db, rows):
            assert all(s.closed for s in src.sessions)
            return original(rows_db, rows)
        monkeypatch.setattr(index, 'put_rows', put)
        def committed_before_ack():
            with closing(settings.connect('search.sqlite')) as reader:
                assert reader.execute("SELECT title FROM docs WHERE number='101'").fetchone()[0] == 'Newtoken'
        src.before_ack = committed_before_ack
        assert index.consume(site, db) == 1
        assert src.events == [{'number': '101', 'token': 'newest'}]
        assert len(src.sessions) == 3 and all(s.closed for s in src.sessions)
        assert db.execute("SELECT title FROM docs").fetchone()[0] == 'Newtoken'
        src.after_queue = src.before_ack = lambda: None
        assert index.consume(site, db) == 1
        assert not src.events
        assert db.execute("SELECT title FROM docs").fetchone()[0] == 'Newesttoken'


@pytest.mark.parametrize('failure', ['disconnect_acks', 'disconnect_commits'])
def test_ack_disconnect_uses_fresh_sessions_and_exact_tokens(site, monkeypatch, failure):
    src = source(monkeypatch)
    setattr(src, failure, 1)
    with closing(settings.connect('search.sqlite')) as db:
        index.initialize(db)
        assert index.consume(site, db) == 1
        assert not src.events
        assert db.execute('SELECT COUNT(*) FROM docs').fetchone()[0] == 1
        assert len(src.sessions) == 3 and all(s.closed for s in src.sessions)


def test_ack_budget_exhaustion_leaves_committed_sqlite_replayable(site, monkeypatch):
    src = source(monkeypatch)
    src.disconnect_acks = 4
    with closing(settings.connect('search.sqlite')) as db:
        index.initialize(db)
        with pytest.raises(pymysql.OperationalError) as caught:
            index.consume(site, db)
        assert caught.value.indexer_phase == 'index.queue.ack'
        assert len(src.sessions) == 5 and all(s.closed for s in src.sessions)
        assert src.events and db.execute('SELECT COUNT(*) FROM docs').fetchone()[0] == 1
        assert index.consume(site, db) == 1
        assert not src.events


def test_source_rollback_and_close_do_not_mask_read_disconnect(site, monkeypatch):
    src = source(monkeypatch)
    src.disconnect_reads = 4
    src.broken_cleanup = True
    with closing(settings.connect('search.sqlite')) as db:
        index.initialize(db)
        with pytest.raises(pymysql.OperationalError) as caught:
            index.consume(site, db)
        assert caught.value.args[0] == 2013
        assert caught.value.indexer_phase == 'index.queue.read'
        assert len(src.sessions) == 4 and all(s.closed for s in src.sessions)
        assert db.execute('SELECT COUNT(*) FROM docs').fetchone()[0] == 0


@pytest.mark.parametrize('empty', [False, True])
def test_author_batch_closes_mysql_before_merge_or_ddl(site, monkeypatch, empty):
    src = source(monkeypatch)
    src.rows = [] if empty else [{'number': '101', 'author_data': '[{"id":"42","preferredName":"Fixture"}]'}]
    with closing(settings.connect('search.sqlite')) as db:
        index.initialize(db)
        index.put_rows(db, [paper()])
        db.commit()
        original = authors.sync_rows
        def merge(*args, **kwargs):
            assert src.sessions and all(s.closed for s in src.sessions)
            return original(*args, **kwargs)
        monkeypatch.setattr(authors, 'sync_rows', merge)
        def trace(sql):
            if sql.startswith('CREATE INDEX IF NOT EXISTS papers_by_author'):
                assert all(s.closed for s in src.sessions)
        db.set_trace_callback(trace)
        assert authors.backfill_step(site, db)
        assert all(s.closed for s in src.sessions)
        if empty:
            assert index.metadata(db)['authors_phase'] == 'consolidating'
        else:
            assert db.execute('SELECT identity_key FROM paper_authors').fetchone()[0] == 'ieee:42'


def test_connection_timeout_journal_and_initialization_cleanup(site, monkeypatch):
    with closing(settings.connect('search.sqlite', busy_timeout=30000)) as writer:
        assert writer.execute('PRAGMA busy_timeout').fetchone()[0] == 30000
        assert writer.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
        assert writer.execute('PRAGMA synchronous').fetchone()[0] == 1
        assert writer.execute('PRAGMA wal_autocheckpoint').fetchone()[0] == 1000
        assert writer.execute('PRAGMA journal_size_limit').fetchone()[0] == 64 * 1024**2
        with closing(settings.connect('search.sqlite', read_only=True)) as reader:
            assert reader.execute('PRAGMA busy_timeout').fetchone()[0] == 5000
            assert reader.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
            with pytest.raises(sqlite3.OperationalError, match='readonly'):
                reader.execute('CREATE TABLE forbidden (value)')
    with closing(settings.connect('fulltext.sqlite')) as db:
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'delete'
    failure = busy()
    closed = []
    class Broken:
        def execute(self, sql):
            raise failure
        def close(self):
            closed.append(True)
            raise RuntimeError('close-failure')
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: Broken())
    with pytest.raises(sqlite3.OperationalError) as caught:
        settings.connect('search.sqlite')
    assert caught.value is failure and closed == [True]


def test_actual_sqlite_busy_recovers_at_transaction_boundary(site, monkeypatch):
    with closing(settings.connect('contention.sqlite', busy_timeout=0)) as db, closing(
            settings.connect('contention.sqlite', busy_timeout=0)) as blocker:
        db.execute('CREATE TABLE value(n)')
        blocker.execute('BEGIN IMMEDIATE')
        waits = []
        def release(delay):
            waits.append(delay)
            blocker.rollback()
        monkeypatch.setattr(settings.time, 'sleep', release)
        settings.sqlite_transaction(db, 'test.write', lambda: db.execute('INSERT INTO value VALUES(1)'))
        assert waits == [0] and db.execute('SELECT n FROM value').fetchone()[0] == 1


class FaultDB:
    def __init__(self, db, hook):
        self.db, self.hook = db, hook
    def execute(self, sql, *args):
        self.hook('execute', sql)
        return self.db.execute(sql, *args)
    def executemany(self, sql, *args):
        self.hook('executemany', sql)
        return self.db.executemany(sql, *args)
    def commit(self):
        self.hook('commit', '')
        return self.db.commit()
    def rollback(self):
        self.hook('rollback', '')
        return self.db.rollback()


class Provider:
    def __init__(self):
        self.catalog_calls, self.document_calls = [], []
        self.version = 'v1'
        self.catalog_error = self.document_error = None
    def agent_document_catalog(self, cursor, limit):
        self.catalog_calls.append(cursor)
        if self.catalog_error:
            raise self.catalog_error
        return {'items': [{'number': '101', 'version': self.version, 'state': 'ready'}],
                'cursor': self.version, 'more': False}
    def agent_document(self, number, version):
        self.document_calls.append((number, version))
        if self.document_error:
            raise self.document_error
        return {'version': version, 'html': '<p>Oldtoken</p>' if version == 'v1' else '<p>Newtoken</p>'}


def initial_body(db):
    fulltext.initialize(db)
    fulltext.store_document(db, '101', 'v1', 'fixture', fulltext.passages('<p>Oldtoken</p>'))
    db.execute("INSERT INTO catalog(number,version,state,seen_at) VALUES('101','v2','ready','old')")
    fulltext.save_meta(db, catalog_cursor='old', phase='ready')
    db.commit()


def assert_old_body(db):
    assert db.execute("SELECT version FROM documents WHERE number='101'").fetchone()[0] == 'v1'
    assert db.execute("SELECT COUNT(*) FROM passage_search WHERE passage_search MATCH 'Oldtoken'").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM passage_search WHERE passage_search MATCH 'Newtoken'").fetchone()[0] == 0


@pytest.mark.parametrize('exhaust', [False, True])
def test_catalog_commit_busy_never_advances_uncommitted_cursor(site, exhaust):
    provider = Provider()
    provider.version = 'v2'
    calls = []
    with closing(settings.connect('fulltext.sqlite')) as db:
        initial_body(db)
        # Exercise tombstones and their FTS deletion in the same catalog transaction.
        original_catalog = provider.agent_document_catalog
        def page(cursor, limit):
            result = original_catalog(cursor, limit)
            result['items'][0]['state'] = 'unavailable'
            return result
        provider.agent_document_catalog = page
        def fault(kind, sql):
            if kind == 'commit':
                calls.append(1)
                if exhaust or len(calls) == 1:
                    raise busy()
        wrapped = FaultDB(db, fault)
        if exhaust:
            with pytest.raises(sqlite3.OperationalError):
                fulltext.catalog_step(wrapped, provider, 'old')
            assert len(calls) == 4
            assert fulltext.metadata(db)['catalog_cursor'] == 'old'
            assert db.execute('SELECT state FROM catalog').fetchone()[0] == 'ready'
            assert_old_body(db)
        else:
            assert fulltext.catalog_step(wrapped, provider, 'old') == ('v2', False)
            assert len(calls) == 2
            assert fulltext.metadata(db)['catalog_cursor'] == 'v2'
            assert db.execute('SELECT COUNT(*) FROM documents').fetchone()[0] == 0
        assert provider.catalog_calls == ['old']


@pytest.mark.parametrize('where', ['provider', 'commit', 'write'])
@pytest.mark.parametrize('exhaust', [False, True])
def test_document_infrastructure_retry_never_spends_content_budget(site, monkeypatch, where, exhaust):
    provider = Provider()
    provider.version = 'v2'
    calls = []
    with closing(settings.connect('fulltext.sqlite')) as db:
        initial_body(db)
        history = json.dumps([{'at': 'old', 'error': 'ValueError'}])
        db.execute("INSERT INTO index_retries(number,version,attempts,failures,error) VALUES('101','v2',4,?,'ValueError')",
                   (history,))
        db.commit()
        def fault():
            calls.append(1)
            if exhaust or len(calls) == 1:
                raise busy(sqlite3.SQLITE_LOCKED | (1 << 8))
        if where == 'provider':
            original = provider.agent_document
            def read(*args):
                fault()
                return original(*args)
            provider.agent_document = read
        if where == 'write':
            original_write = fulltext.store_document
            def write(*args):
                original_write(*args)
                fault()  # after DELETE + FTS replacement inserts
            monkeypatch.setattr(fulltext, 'store_document', write)
        wrapped = FaultDB(db, lambda kind, sql: fault() if where == 'commit' and kind == 'commit' else None)
        if exhaust:
            with pytest.raises(sqlite3.OperationalError):
                fulltext.index_pending(wrapped, provider)
            assert len(calls) == 4
            assert_old_body(db)
        else:
            assert fulltext.index_pending(wrapped, provider) == 1
            assert len(calls) == 2
            assert db.execute('SELECT version FROM documents').fetchone()[0] == 'v2'
        retry = db.execute('SELECT * FROM index_retries').fetchone()
        assert retry['attempts'] == 4 and retry['failures'] == history
        assert bool(retry['resolved_at']) is not exhaust


def test_content_failure_bookkeeping_busy_counts_one_attempt(site):
    provider = Provider()
    provider.document_error = ValueError(SECRET)
    with closing(settings.connect('fulltext.sqlite')) as db:
        initial_body(db)
        calls = []
        def fault(kind, sql):
            if kind == 'commit':
                calls.append(1)
                if len(calls) == 1:
                    raise busy()
        assert fulltext.index_pending(FaultDB(db, fault), provider) == 1
        retry = db.execute('SELECT * FROM index_retries').fetchone()
        assert retry['attempts'] == 1 and len(json.loads(retry['failures'])) == 1
        assert SECRET not in retry['failures'] and retry['error'] == 'ValueError'
        assert provider.document_calls == [('101', 'v2')]
        assert_old_body(db)


def test_rollback_failure_preserves_original_and_does_not_record_content_failure(site, monkeypatch):
    failure = RuntimeError(SECRET)
    with closing(settings.connect('fulltext.sqlite')) as db:
        initial_body(db)
        def broken_write(*args):
            raise failure
        def fault(kind, sql):
            if kind == 'rollback':
                raise OSError('rollback-failure')
        monkeypatch.setattr(fulltext, 'store_document', broken_write)
        with pytest.raises(RuntimeError) as caught:
            fulltext.index_pending(FaultDB(db, fault), Provider())
        assert caught.value is failure
        db.rollback()
        assert db.execute('SELECT COUNT(*) FROM index_retries').fetchone()[0] == 0
        assert_old_body(db)


@pytest.mark.parametrize('command', ['index', 'fulltext-index'])
def test_cli_infrastructure_budget_exhaustion_is_nonzero_and_sanitized(site, monkeypatch, capsys, command):
    import siftra.web.cli as web_cli
    monkeypatch.setattr(cli.Config, 'load', lambda filename: site)
    if command == 'fulltext-index':
        provider = Provider()
        provider.catalog_error = busy()
        monkeypatch.setattr(web_cli, 'run', lambda config, **kwargs: fulltext.run_fulltext_index(
            config, once=True, providers=SimpleNamespace(providers=[provider])))
        expected_phase = 'fulltext.catalog.read'
    else:
        src = source(monkeypatch)
        src.disconnect_reads = 4
        with closing(settings.connect('search.sqlite')) as db:
            index.initialize(db)
            index.save_meta(db, phase='ready', authors_phase='ready', capture_seeded_version=1)
            db.commit()
        import siftra.web.capture as capture
        monkeypatch.setattr(capture, 'require_ready', lambda store: None)
        monkeypatch.setattr(web_cli, 'run', lambda config, **kwargs: index.run_index(config, once=True))
        expected_phase = 'index.queue.read'
    assert cli.main(['web', command, '--once']) == 1
    captured = capsys.readouterr()
    response, diagnostic = json.loads(captured.out), json.loads(captured.err)['diagnostic']
    assert response['status'] == 'error' and response['error_type'] == 'OperationalError'
    assert response['code'] == 'operation_failed'
    assert response['message'] == 'Operation failed. Run siftra doctor and inspect the task state.'
    assert diagnostic['command'] == 'web' and diagnostic['phase'] == expected_phase
    assert diagnostic['exception_class'] == 'OperationalError'
    assert diagnostic['location']['line'] > 0 and '/' not in diagnostic['location']['file']
    assert SECRET not in captured.out + captured.err
    if command == 'fulltext-index':
        assert len(provider.catalog_calls) == 4
        assert diagnostic['exception_module'] == 'sqlite3' and diagnostic['sqlite_errorcode'] == sqlite3.SQLITE_BUSY
        with closing(settings.connect('fulltext.sqlite')) as db:
            assert 'catalog_cursor' not in fulltext.metadata(db)
            assert db.execute('SELECT COUNT(*) FROM index_retries').fetchone()[0] == 0
    else:
        assert len(src.sessions) == 5
        assert diagnostic['exception_module'] == 'pymysql.err' and diagnostic['errno'] == 2013


def test_cli_config_failure_is_generic_and_restores_environment(monkeypatch, capsys):
    monkeypatch.setenv('SIFTRA_CONFIG', 'previous-profile')
    def fail(filename):
        raise OSError(13, SECRET)
    monkeypatch.setattr(cli.Config, 'load', fail)
    assert cli.main(['--config', 'fixture-profile.json', 'doctor']) == 1
    import os
    assert os.environ['SIFTRA_CONFIG'] == 'previous-profile'
    captured = capsys.readouterr()
    assert SECRET not in captured.out + captured.err
    diagnostic = json.loads(captured.err)['diagnostic']
    assert diagnostic['phase'] == 'config.load' and diagnostic['errno'] == 13


@pytest.mark.parametrize('error', [sqlite3.OperationalError(SECRET), pymysql.ProgrammingError(1146, SECRET),
                                 pymysql.OperationalError(1045, SECRET), TimeoutError(SECRET)])
def test_unclassified_errors_are_not_blindly_retried(error):
    calls = []
    def fail():
        calls.append(1)
        raise error
    with pytest.raises(type(error)) as caught:
        settings.retry_database('test.boundary', fail)
    assert caught.value is error and calls == [1]


def test_author_disconnect_budget_is_not_multiplied_by_sqlite_retry(site, monkeypatch):
    src = source(monkeypatch)
    src.disconnect_reads = 4
    with closing(settings.connect('search.sqlite')) as db:
        index.initialize(db)
        with pytest.raises(pymysql.OperationalError) as caught:
            authors.backfill_step(site, db)
        assert caught.value.indexer_phase == 'index.authors.read'
        assert len(src.sessions) == 4 and all(s.closed for s in src.sessions)
        assert 'authors_last_number' not in index.metadata(db)


def test_catalog_provider_busy_recovers_without_skipping_cursor(site):
    provider = Provider()
    original = provider.agent_document_catalog
    calls = []
    def catalog(cursor, limit):
        calls.append(cursor)
        if len(calls) == 1:
            raise busy()
        return original(cursor, limit)
    provider.agent_document_catalog = catalog
    result = fulltext.run_fulltext_index(site, once=True, providers=SimpleNamespace(providers=[provider]))
    assert result['documents'] == 1 and result['pending'] == 0
    assert calls == [None, None]
    with closing(settings.connect('fulltext.sqlite')) as db:
        assert fulltext.metadata(db)['catalog_cursor'] == 'v1'
        assert db.execute('SELECT COUNT(*) FROM index_retries').fetchone()[0] == 0


def test_actual_sqlite_writer_busy_exhaustion_exits_without_advancing_catalog(site, monkeypatch, capsys):
    import siftra.web.cli as web_cli
    provider = Provider()
    original = provider.agent_document_catalog
    blockers = []
    def catalog(cursor, limit):
        blocker = settings.connect('fulltext.sqlite', busy_timeout=0)
        blocker.execute('BEGIN IMMEDIATE')
        blockers.append(blocker)
        return original(cursor, limit)
    provider.agent_document_catalog = catalog
    requested_timeouts = []
    def connect(name, busy_timeout):
        requested_timeouts.append(busy_timeout)
        return settings.connect(name, busy_timeout=0)
    monkeypatch.setattr(fulltext, 'connect', connect)
    monkeypatch.setattr(cli.Config, 'load', lambda filename: site)
    monkeypatch.setattr(web_cli, 'run', lambda config, **kwargs: fulltext.run_fulltext_index(
        config, once=True, providers=SimpleNamespace(providers=[provider])))
    waits = []
    monkeypatch.setattr(settings.time, 'sleep', lambda delay: waits.append(delay))
    try:
        assert cli.main(['web', 'fulltext-index', '--once']) == 1
    finally:
        for blocker in blockers:
            blocker.rollback()
            blocker.close()
    assert requested_timeouts == [30000] and len(waits) == 3
    captured = capsys.readouterr()
    diagnostic = json.loads(captured.err)['diagnostic']
    assert diagnostic['phase'] == 'fulltext.catalog.write'
    assert diagnostic['sqlite_errorcode'] == sqlite3.SQLITE_BUSY
    assert json.loads(captured.out)['status'] == 'error'
    with closing(settings.connect('fulltext.sqlite')) as db:
        assert 'catalog_cursor' not in fulltext.metadata(db)
        assert db.execute('SELECT COUNT(*) FROM catalog').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM index_retries').fetchone()[0] == 0


def test_error_status_write_never_commits_when_rollback_failed(site, monkeypatch):
    failure = ValueError(SECRET)
    commits = []
    with closing(settings.connect('fulltext.sqlite')) as db:
        initial_body(db)
        def fail_initialize(db):
            db.execute("UPDATE documents SET version='partial'")
            raise failure
        def fault(kind, sql):
            if kind == 'rollback':
                raise RuntimeError('rollback-failure')
            if kind == 'commit':
                commits.append(1)
        monkeypatch.setattr(fulltext, 'initialize', fail_initialize)
        with pytest.raises(ValueError) as caught:
            fulltext._run_fulltext_index(FaultDB(db, fault), Provider(), None, True, False)
        assert caught.value is failure and not commits
        db.rollback()
        assert_old_body(db)

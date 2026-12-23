import multiprocessing
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from siftra.web import index
from siftra.web.settings import connect, state_dir


def paper(number):
    return {'number': str(number), 'data': {'articleTitle': 'Walprobe publication'},
            'abstract_state': 'pending', 'keywords_state': 'pending'}


QUERY = {'q': 'Walprobe', 'totals': 'only'}


def test_writer_migrates_legacy_database_and_reader_keeps_mode(tmp_path, monkeypatch):
    monkeypatch.setenv('SIFTRA_WEB_STATE', str(tmp_path))
    with closing(sqlite3.connect(tmp_path / 'search.sqlite')) as legacy:
        legacy.execute('CREATE TABLE fixture (value)')
        legacy.execute('INSERT INTO fixture VALUES (42)')
        legacy.commit()

    with closing(connect('search.sqlite', read_only=True)) as reader:
        assert reader.execute('PRAGMA journal_mode').fetchone()[0] == 'delete'
    with closing(connect('search.sqlite')) as writer:
        assert writer.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
        assert writer.execute('SELECT value FROM fixture').fetchone()[0] == 42


def test_cache_observes_commit_without_checkpoint_and_ignores_rollback(tmp_path, monkeypatch):
    monkeypatch.setenv('SIFTRA_WEB_STATE', str(tmp_path))
    path = state_dir() / 'search.sqlite'
    with closing(connect('search.sqlite')) as writer:
        index.initialize(writer)
        writer.execute('PRAGMA wal_autocheckpoint=0')
        assert tuple(writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()) == (0, 0, 0)
        before = path.stat()
        assert index.search(QUERY)['total'] == 0

        index.put_rows(writer, [paper(100)])
        result = index.search(QUERY)
        assert result['total'] == 0 and result['cache_hit']
        writer.rollback()
        assert index.search(QUERY)['cache_hit']

        index.put_rows(writer, [paper(100)])
        writer.commit()
        after = path.stat()
        assert (after.st_ino, after.st_mtime_ns, after.st_size) == (before.st_ino, before.st_mtime_ns, before.st_size)
        assert path.with_name('search.sqlite-wal').stat().st_size > 0
        result = index.search(QUERY)
        assert result['total'] == 1 and not result['cache_hit']
        assert index.search(QUERY)['cache_hit']

        # The cached generation's observer remains open but holds no read transaction.
        assert tuple(writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()) == (0, 0, 0)
        assert path.with_name('search.sqlite-wal').stat().st_size == 0
        assert index.search(QUERY)['total'] == 1


def write_index(start, committed, last):
    with closing(connect('search.sqlite')) as writer:
        writer.execute('PRAGMA wal_autocheckpoint=0')
        if not start.wait(10):
            raise TimeoutError('Concurrent readers did not start')
        for number in range(1, last + 1):
            index.put_rows(writer, [paper(number)])
            writer.commit()
            committed.value = number
            time.sleep(0.003)


def test_index_process_commits_are_visible_to_parallel_searches(tmp_path, monkeypatch):
    monkeypatch.setenv('SIFTRA_WEB_STATE', str(tmp_path))
    context = multiprocessing.get_context('spawn')
    start, committed, last = context.Event(), context.Value('i', 0), 40
    writer = context.Process(target=write_index, args=(start, committed, last))

    # Keep this connection open so the writer exit cannot perform a final checkpoint.
    with closing(connect('search.sqlite')) as keeper:
        index.initialize(keeper)
        assert tuple(keeper.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()) == (0, 0, 0)
        before = keeper.execute('PRAGMA data_version').fetchone()[0]
        assert index.search(QUERY)['total'] == 0
        writer.start()

        def search_while_writing():
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                minimum = committed.value
                result = index.search(QUERY)
                assert minimum <= result['total'] <= last
                if minimum == last:
                    return
                time.sleep(0.001)
            raise TimeoutError('Concurrent index writer did not finish')

        try:
            with ThreadPoolExecutor(max_workers=6) as pool:
                readers = [pool.submit(search_while_writing) for _ in range(6)]
                start.set()
                for reader in readers:
                    reader.result(timeout=20)
            writer.join(5)
            assert writer.exitcode == 0
            assert keeper.execute('PRAGMA data_version').fetchone()[0] != before
            wal = tmp_path / 'search.sqlite-wal'
            assert wal.stat().st_size > 0
            assert tuple(keeper.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()) == (0, 0, 0)
            assert wal.stat().st_size == 0
        finally:
            if writer.is_alive():
                writer.terminate()
            writer.join(5)


def test_search_cache_hit_reuses_generation_db_and_falls_back_on_error(tmp_path, monkeypatch):
    monkeypatch.setenv('SIFTRA_WEB_STATE', str(tmp_path))
    with closing(connect('search.sqlite')) as writer:
        index.initialize(writer)
        index.save_meta(writer, phase='ready', checked_at=index.now())
        index.put_rows(writer, [paper(200)])
        writer.commit()

        # First search populates the cache (cache miss).
        first = index.search(QUERY)
        assert first['total'] == 1 and not first['cache_hit']

        # Cache hit must reuse _GENERATION_DB without calling connect('search.sqlite', read_only=True).
        connect_calls = []
        real_connect = index.connect

        def spy_connect(*args, **kwargs):
            connect_calls.append((args, kwargs))
            return real_connect(*args, **kwargs)

        monkeypatch.setattr(index, 'connect', spy_connect)
        hit = index.search(QUERY)
        assert hit['cache_hit'] and hit['total'] == 1 and hit['index']['phase'] == 'ready'
        assert connect_calls == []

        # If metadata(_GENERATION_DB) raises, search() falls back cleanly to connect('search.sqlite', read_only=True).
        real_metadata = index.metadata

        def flaky_metadata(db):
            if db is index._GENERATION_DB:
                raise sqlite3.OperationalError('transient read failure')
            return real_metadata(db)

        monkeypatch.setattr(index, 'metadata', flaky_metadata)
        recovered = index.search(QUERY)
        assert recovered['cache_hit'] and recovered['total'] == 1 and recovered['index']['phase'] == 'ready'
        assert len(connect_calls) == 1
        assert connect_calls[0] == (('search.sqlite',), {'read_only': True})

        # Reusing _GENERATION_DB must leave no open read transaction blocking WAL truncation.
        assert tuple(writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()) == (0, 0, 0)

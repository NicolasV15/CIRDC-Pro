"""Immutable reference history, read-only cross-links and advisor expansion."""
import hashlib
import json
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from test_cnki_shards import mysql_options  # noqa: F401 - shared isolated-server fixture

from siftra.cnki import index, pipeline, references, shards
from siftra.cnki.reference_linker import ReferenceLinker, first_surname, normalize_reference
from siftra.cnki.store import LocalStore

IEEE_DOI = '10.1109/jssc.2023.3281234'
CNKI_DOI = '10.27154/d.cnki.testu.2025.000002'
ARXIV_DOI = '10.48550/arxiv.2403.01234'
LONG_TITLE = 'A low noise analog frontend architecture'


@pytest.fixture
def library(tmp_path):
    config = dict(raw_root=str(tmp_path / 'data'), state_dir=str(tmp_path / 'state'),
                  index_path=str(tmp_path / 'cnki.sqlite'), database_id='cnki-reference-test')
    path = tmp_path / 'seed.jsonl'
    papers = [dict(title='源端学位论文', author='张三', institution='甲大学', advisors=['李老师', '王老师'],
                   degree='doctoral', degree_year=2026, kns_filename='1026001.nh', major='微电子'),
              dict(title='低功耗集成电路传感器设计方法研究', author='王安', institution='乙大学', advisors=['李老师'],
                   degree='master', degree_year=2025, kns_filename='1025002.nh', doi=CNKI_DOI)]
    path.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in papers))
    pipeline.import_local(config, path)
    ieee = tmp_path / 'search.sqlite'
    db = sqlite3.connect(ieee)
    db.executescript('''CREATE TABLE docs(id INTEGER PRIMARY KEY,number TEXT,doi TEXT,title TEXT,authors TEXT,year INTEGER);
                       CREATE INDEX docs_doi ON docs(doi);''')
    db.execute('INSERT INTO docs VALUES (1,?,?,?,?,?)', ('101', IEEE_DOI, LONG_TITLE, 'John Smith;Alice Chen', 2023))
    db.commit()
    db.close()
    arxiv = tmp_path / 'arxiv.sqlite'
    db = sqlite3.connect(arxiv)
    db.execute('CREATE TABLE documents(id INTEGER PRIMARY KEY,arxiv_id TEXT,doi TEXT,title TEXT,authors TEXT,year INTEGER,deleted INTEGER)')
    db.execute('INSERT INTO documents VALUES (7,?,?,?,?,?,0)', ('2403.01234', ARXIV_DOI,
               'Cryogenic control of superconducting quantum circuits', 'Jane Doe', 2024))
    db.commit()
    db.close()
    config['reference_indexes'] = dict(ieee=str(ieee), arxiv=str(arxiv))
    return config


@pytest.fixture
def store(library):
    db = LocalStore(library)
    yield db
    db.close()


def link(config, **raw):
    with ReferenceLinker(config) as linker:
        return linker.link(normalize_reference(raw, 1))


def write(store, items, **kwargs):
    with shards.writer_lock(store.config):
        return references.ingest(store, 1, items, **kwargs)


def test_exact_doi_arxiv_filename_and_scholar(library):
    for doi, kind, target in ((IEEE_DOI.upper(), 'ieee_paper', '/papers/101'),
                              (ARXIV_DOI, 'arxiv_paper', '/arxiv/papers/7'),
                              (CNKI_DOI, 'cnki_paper', '/cnki/papers/2')):
        item = link(library, text='Citation doi:' + doi + '.', target_url='javascript:alert(1)')
        assert item['target_kind'] == kind and item['target_url'] == target
        assert item['match_method'] == 'doi'
    assert link(library, text='Malformed arXiv:2403.012345')['target_kind'] == 'scholar'
    item = link(library, text='Preprint arXiv:2403.01234v2')
    assert item['target_url'] == '/arxiv/papers/7' and item['match_method'] == 'arxiv_id'
    for text in ('filename=1025002.NH', 'filename=1025002.nh.', 'C8 APPINFOSIGN=1025002.nh', 'Thesis 1025002.nh'):
        assert link(library, text=text)['target_url'] == '/cnki/papers/2'
    fallback = link(library, text='Unknown <script> text & query', title='Unknown title')
    assert fallback['target_kind'] == 'scholar' and fallback['target_id'] is None
    url = urlsplit(fallback['target_url'])
    assert url.scheme == 'https' and url.hostname == 'scholar.google.com'
    assert parse_qs(url.query)['q'] == ['Unknown title']
    assert parse_qs(urlsplit(link(library, doi='10.9999/unknown', title='Title')['target_url']).query)['q'] == ['10.9999/unknown']


def test_identifier_priority(library):
    item = link(library, text='Mixed', doi=IEEE_DOI, arxiv_id='2403.01234', cnki_key='1025002.nh')
    assert item['target_kind'] == 'ieee_paper'
    item = link(library, text='Mixed', arxiv_id='2403.01234', cnki_key='1025002.nh')
    assert item['target_kind'] == 'arxiv_paper'


def test_long_title_year_author_unique_and_ambiguity(library):
    item = link(library, title='A LOW-NOISE, Analog Frontend Architecture!', year=2024, authors=['J. Smith'])
    assert item['target_url'] == '/papers/101' and item['match_method'] == 'title_year_author'
    item = link(library, title='低功耗集成电路传感器设计方法研究', year=2024, authors=['王安'])
    assert item['target_url'] == '/cnki/papers/2'
    for fields in (dict(year=2026, authors=['J. Smith']), dict(year=2023, authors=['Jane Doe']), dict(year=2023)):
        assert link(library, title=LONG_TITLE, **fields)['target_kind'] == 'scholar'
    db = sqlite3.connect(library['reference_indexes']['arxiv'])
    db.execute('INSERT INTO documents VALUES (8,?,?,?,?,?,0)', ('2301.01234', None, LONG_TITLE, 'John Smith', 2023))
    db.commit()
    db.close()
    assert link(library, title=LONG_TITLE, year=2023, authors=['John Smith'])['target_kind'] == 'scholar'


def test_short_titles_and_duplicate_dois_never_force_links(library):
    db = sqlite3.connect(library['reference_indexes']['ieee'])
    db.execute('INSERT INTO docs VALUES (2,?,?,?,?,?)', ('102', IEEE_DOI, 'Short title', 'John Smith', 2023))
    db.commit()
    db.close()
    assert link(library, title='Short title', year=2023, authors=['John Smith'])['target_kind'] == 'scholar'
    item = link(library, doi=IEEE_DOI)
    assert item['target_kind'] == 'scholar' and item['match_method'] == 'ambiguous_doi'


def test_readonly_connections_do_not_modify_indexes(library):
    files = [Path(library['index_path']), *(Path(p) for p in library['reference_indexes'].values())]
    before = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    with ReferenceLinker(library) as linker:
        for source in linker.sources.values():
            db = source['db']
            assert db.execute('PRAGMA query_only').fetchone()[0] == 1
            with pytest.raises(sqlite3.OperationalError):
                db.execute('CREATE TABLE forbidden_write(id INTEGER)')
        linker.link(normalize_reference({'doi': IEEE_DOI}, 1))
    with pytest.raises(ValueError, match='reference_index_identity_mismatch'):
        with ReferenceLinker({**library, 'database_id': 'incorrect-identity'}):
            pass
    assert before == {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


def test_missing_configured_index_fails_without_creation(library, tmp_path):
    missing = tmp_path / 'absent.sqlite'
    config = {**library, 'reference_indexes': {'ieee': str(missing)}}
    with pytest.raises(ValueError, match='reference_index_unavailable'):
        with ReferenceLinker(config):
            pass
    assert not missing.exists()
    for invalid in ('', None):
        with pytest.raises(ValueError, match='invalid_reference_index_path'):
            with ReferenceLinker({**library, 'reference_indexes': {'ieee': invalid}}):
                pass
    assert link({**library, 'reference_indexes': {}}, title='Unknown')['target_kind'] == 'scholar'


def test_arxiv_fts_layout_and_document_doi(library, tmp_path):
    path = tmp_path / 'fts.sqlite'
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE documents(id INTEGER PRIMARY KEY,arxiv_id TEXT,content_hash TEXT)')
    db.execute('CREATE VIRTUAL TABLE metadata USING fts5(arxiv_id UNINDEXED,title,authors,abstract,categories)')
    db.execute('INSERT INTO documents VALUES (9,?,?)', ('2403.01234', 'test'))
    db.execute('INSERT INTO metadata(rowid,arxiv_id,title,authors) VALUES (9,?,?,?)',
               ('2403.01234', 'Cryogenic control of superconducting quantum circuits', 'Jane Doe'))
    db.commit()
    db.close()
    config = {**library, 'reference_indexes': {'arxiv': str(path)}}
    assert link(config, arxiv_id='2403.01234')['target_url'] == '/arxiv/papers/9'
    assert link(config, title='Cryogenic control of superconducting quantum circuits', year=2024, authors=['J. Doe'])['target_url'] == '/arxiv/papers/9'
    path = tmp_path / 'document.sqlite'
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE documents(id INTEGER PRIMARY KEY,arxiv_id TEXT,document TEXT,deleted INTEGER)')
    db.execute('INSERT INTO documents VALUES (10,?,?,0)', ('2403.01234', json.dumps({'doi': ARXIV_DOI, 'title': 'Preprint'})))
    db.commit()
    db.close()
    assert link({**library, 'reference_indexes': {'arxiv': str(path)}}, doi=ARXIV_DOI)['target_url'] == '/arxiv/papers/10'


@pytest.mark.parametrize(('value', 'surname'), [
    ('Loh G.H.', 'loh'), ('Zhu Z.M.', 'zhu'), ('Rahman A', 'rahman'), ('Abdullah M F', 'abdullah'),
    ('Nguyen J.-M.', 'nguyen'), ('John Smith AND Jane Doe', 'smith'),
    ('Loh，G. H.; Reif, R.', 'loh'), ('张三等', '张'), ('欧阳某；张三', '欧阳'),
    ('John Smith et al.', 'smith'), ('J. Smith', 'smith'),
])
def test_first_surname_handles_initials_and_multiple_author_formats(value, surname):
    assert first_surname(value) == surname


def test_indexed_doi_handles_mixed_spellings_and_keeps_ambiguity(library):
    with sqlite3.connect(library['reference_indexes']['ieee']) as db:
        db.execute('UPDATE docs SET doi=? WHERE id=1', ('10.1109/JoUrNal.2023.3281234',))
    item = link(library, doi='10.1109/journal.2023.3281234')
    assert item['target_id'] == '101' and item['match_method'] == 'doi'
    with sqlite3.connect(library['reference_indexes']['ieee']) as db:
        db.execute('INSERT INTO docs VALUES (2,?,?,?,?,?)',
                   ('102', '10.1109/journal.2023.3281234', 'Another article', 'John Smith', 2023))
    assert link(library, doi='10.1109/journal.2023.3281234')['match_method'] == 'ambiguous_doi'


def test_ieee_fts_prefilter_rechecks_year_title_and_surname(library):
    with sqlite3.connect(library['reference_indexes']['ieee']) as db:
        db.execute("CREATE VIRTUAL TABLE search USING fts5(title, content='docs', content_rowid='id')")
        db.execute("INSERT INTO search(search) VALUES('rebuild')")
    with ReferenceLinker(library) as linker:
        trace = []
        linker.sources['ieee']['db'].set_trace_callback(trace.append)
        item = normalize_reference(dict(title=LONG_TITLE, year=2023, authors=['Smith J.H.']), 1)
        assert linker.link(item)['target_id'] == '101'
        assert any('search MATCH' in sql and 'LIMIT 64' in sql for sql in trace)
        assert any('d.id IN (1)' in sql and 'cnki_norm_title' in sql for sql in trace)
        assert linker.link({**item, 'authors': ['Doe J.']})['target_kind'] == 'scholar'
        assert linker.link({**item, 'year': 2020})['target_kind'] == 'scholar'


def test_snapshots_immutable_idempotent_and_paginated(store):
    first = write(store, [{'text': 'One', 'doi': IEEE_DOI}, {'text': 'Two', 'arxiv_id': '2403.01234'}])
    version = first['version']
    row = store.query('SELECT * FROM cnki_reference_snapshots')[0]
    path = shards.safe_path(store.config, row['path'])
    original = path.read_bytes()
    assert hashlib.sha256(original).hexdigest() == row['digest']
    assert write(store, [{'text': 'One', 'doi': IEEE_DOI}, {'text': 'Two', 'arxiv_id': '2403.01234'}])['version'] == version
    assert len(store.query('SELECT * FROM cnki_reference_snapshots')) == 1
    page = references.read(store, 1, limit=1)
    assert page['total'] == 2 and page['next_offset'] == 1 and page['items'][0]['order'] == 1
    assert references.read(store, 1, offset=1, limit=1)['next_offset'] is None
    assert references.read(store, 1, order=2)['item']['target_kind'] == 'arxiv_paper'
    with pytest.raises(ValueError, match='immutable_reference_version_conflict'):
        write(store, [{'text': 'Changed'}], version=version)
    assert path.read_bytes() == original
    failed = references.read(store, 1)
    assert failed['state'] == 'failed' and failed['snapshot_state'] == 'complete'
    assert failed['version'] == version and failed['total'] == 2 and len(failed['items']) == 2
    second = write(store, [{'text': 'New observation'}])
    assert second['version'] != version and len(store.query('SELECT * FROM cnki_reference_snapshots')) == 2
    assert references.read(store, 1, version=version)['total'] == 2
    assert path.read_bytes() == original


@pytest.mark.parametrize('state', ['missing', 'queued', 'fetching', 'unavailable', 'blocked', 'failed', 'disabled'])
def test_attempt_states_retain_successful_snapshot(store, state):
    old = write(store, [{'text': 'Available reference'}])
    current = write(store, None, state=state, error='extractor_unavailable')
    assert current['state'] == state and current['version'] == old['version'] and current['total'] == 1
    assert references.read(store, 1)['items'][0]['text'] == 'Available reference'
    assert len(store.query('SELECT * FROM cnki_reference_snapshots')) == 1


def test_empty_observations_need_confirmation_and_partial_counts(store):
    old = write(store, [{'text': 'Old success'}])
    with pytest.raises(ValueError, match='reference_empty_unconfirmed'):
        write(store, [])
    assert references.status(store, 1)['version'] == old['version']
    assert references.status(store, 1)['total'] == 1
    result = write(store, [], state='no_data', expected_total=0, source_presence='absent', empty_reason='section_absent')
    assert result['state'] == 'no_data' and result['total'] == result['expected_total'] == 0
    assert references.read(store, 1)['items'] == []
    partial = write(store, [{'order': 1, 'text': 'First'}, {'order': 3, 'text': 'Third'}], expected_total=4)
    assert partial['state'] == 'partial' and partial['total'] == 2 and partial['expected_total'] == 4
    with pytest.raises(ValueError, match='reference_count_mismatch'):
        write(store, [{'text': 'Only one'}], state='complete', expected_total=2)
    assert references.status(store, 1)['version'] == partial['version']


def test_snapshot_io_failure_and_orphan_recovery(store, monkeypatch):
    old = write(store, [{'text': 'Existing'}])
    original = references._immutable
    monkeypatch.setattr(references, '_immutable', lambda *a: (_ for _ in ()).throw(OSError('injected')))
    with pytest.raises(OSError):
        write(store, [{'text': 'New'}])
    assert references.status(store, 1)['version'] == old['version']
    assert references.status(store, 1)['state'] == 'failed'
    monkeypatch.setattr(references, '_immutable', original)
    query = store.query
    failed = []

    def once(sql, params=()):
        if sql.startswith('INSERT INTO cnki_reference_snapshots') and not failed:
            failed.append(True)
            raise RuntimeError('injected-insert')
        return query(sql, params)

    monkeypatch.setattr(store, 'query', once)
    with pytest.raises(RuntimeError, match='injected-insert'):
        write(store, [{'text': 'New'}])
    assert len(list(shards.root(store.config).glob('referenceInfo/*/*/*.json'))) == 2
    result = write(store, [{'text': 'New'}])
    assert result['state'] == 'complete'
    assert len(store.query('SELECT * FROM cnki_reference_snapshots')) == 2
    assert len(list(shards.root(store.config).glob('referenceInfo/*/*/*.json'))) == 2


def test_checksum_validation_and_invalid_reads(store):
    result = write(store, [{'text': 'Integrity'}])
    for kwargs in ({'limit': 0}, {'offset': -1}, {'version': '../escape'}, {'order': 0}):
        with pytest.raises(ValueError):
            references.read(store, 1, **kwargs)
    with pytest.raises(ValueError, match='reference_not_found'):
        references.read(store, 1, order=2)
    row = store.query('SELECT path FROM cnki_reference_snapshots WHERE version=%s', (result['version'],))[0]
    shards.safe_path(store.config, row['path']).write_text('tampered')
    with pytest.raises(ValueError, match='reference_snapshot_checksum_mismatch'):
        references.read(store, 1)


def test_link_references_versions_and_failure_state_preserved(store):
    result = write(store, [{'text': 'New DOI', 'doi': '10.9999/new'}])
    original = shards.safe_path(store.config, store.query('SELECT path FROM cnki_reference_snapshots')[0]['path']).read_bytes()
    db = sqlite3.connect(store.config['reference_indexes']['ieee'])
    db.execute('INSERT INTO docs VALUES (3,?,?,?,?,?)', ('103', '10.9999/new', 'A newly indexed paper', 'John Smith', 2024))
    db.commit()
    db.close()
    write(store, None, state='blocked', error='source_blocked')
    linked = references.link_references(store, 1)
    assert linked['processed'] == 1
    read = references.read(store, 1)
    assert read['version'] != result['version'] and read['state'] == 'blocked'
    assert read['items'][0]['target_url'] == '/papers/103'
    assert references.read(store, 1, version=result['version'])['items'][0]['target_kind'] == 'scholar'
    assert original == shards.safe_path(store.config, store.query('SELECT path FROM cnki_reference_snapshots WHERE version=%s', (result['version'],))[0]['path']).read_bytes()


def test_paper_advisors_expansion_grouping_update_and_delete(library):
    db = index.open_index(library['index_path'], readonly=True)
    try:
        groups = db.execute('SELECT institution,advisor_name,COUNT(*) FROM paper_advisors GROUP BY institution,advisor_name').fetchall()
        assert ('甲大学', '李老师', 1) in groups and ('乙大学', '李老师', 1) in groups
        assert db.execute('SELECT advisor_name,advisor_order FROM paper_advisors WHERE paper_id=1 ORDER BY advisor_order').fetchall() == [('李老师', 1), ('王老师', 2)]
        plan = db.execute('EXPLAIN QUERY PLAN SELECT paper_id FROM paper_advisors WHERE institution=? AND advisor_name=? ORDER BY degree_year', ('甲大学', '李老师')).fetchall()
        assert any('USING COVERING INDEX advisor_' in str(row) for row in plan)
    finally:
        db.close()
    patch = Path(library['raw_root']).parent / 'patch.json'
    patch.write_text(json.dumps(dict(paper_id=1, advisors=['新导师'], major='新专业')))
    pipeline.enrich_local(library, patch)
    db = index.open_index(library['index_path'])
    try:
        assert db.execute('SELECT advisor_name,major FROM paper_advisors WHERE paper_id=1 ORDER BY advisor_order').fetchall() == [('新导师', '新专业'), ('李老师', '新专业'), ('王老师', '新专业')]
        doc = json.loads(db.execute('SELECT document FROM documents WHERE id=1').fetchone()[0])
        doc['advisors'] = ['权威修正导师']
        with db:
            index._upsert_index_row(db, 1, doc, 'changed')
        assert db.execute('SELECT advisor_name FROM paper_advisors WHERE paper_id=1').fetchall() == [('权威修正导师',)]
        with db:
            index._upsert_index_row(db, 1, doc, 'deleted', True)
        assert db.execute('SELECT COUNT(*) FROM paper_advisors WHERE paper_id=1').fetchone()[0] == 0
    finally:
        db.close()


def test_enrich_local_end_to_end_and_readonly_cli(library, tmp_path, monkeypatch, capsys):
    from siftra.cnki import __main__ as cli
    patch = tmp_path / 'patch.json'
    patch.write_text(json.dumps(dict(paper_id=1, fields=dict(abstract='完整摘要。', abstract_state='complete',
                     references=[dict(text='IEEE citation', doi=IEEE_DOI), dict(text='CNKI citation', cnki_key='1025002.nh')]))))
    result = pipeline.enrich_local(library, patch)
    assert result['status'] == 'complete' and result['references'][0]['total'] == 2
    store = LocalStore(library)
    try:
        assert store.paper(paper_id=1)['abstract'] == '完整摘要。'
        assert references.read(store, 1)['items'][0]['target_url'] == '/papers/101'
        assert references.read(store, 1)['items'][1]['target_url'] == '/cnki/papers/2'
        assert store.query('SELECT * FROM reference_items')
    finally:
        store.close()
    monkeypatch.setattr(cli, 'load', lambda *a, **k: library)
    for args in (['references', 'status', '1'], ['references', 'read', '1', '--limit', '1'],
                 ['references', 'read', '1', '--order', '2'], ['link-references', '--paper-id', '1'],
                 ['link-references', '--paper-id', '1', '--local']):
        assert cli.main(['--config', 'private.json', *args]) == 0
    before = Path(library['index_path']).read_bytes()
    assert cli.main(['--config', 'private.json', 'references', 'read', '1']) == 0
    assert Path(library['index_path']).read_bytes() == before
    capsys.readouterr()


def test_reference_patch_validation_before_metadata_write(library, tmp_path):
    patch = tmp_path / 'patch.json'
    patch.write_text(json.dumps(dict(paper_id=1, abstract='不可提前写入', references=[dict(order=1, text='A'), dict(order=1, text='B')])))
    with pytest.raises(ValueError, match='duplicate_reference_order'):
        pipeline.enrich_local(library, patch)
    store = LocalStore(library)
    try:
        assert store.paper(paper_id=1)['abstract'] is None
        assert references.status(store, 1)['state'] == 'missing'
    finally:
        store.close()


def test_mysql_enrich_snapshots_and_sqlite_mirrors(tmp_path, mysql_options):
    from siftra.cnki.schema import connection, initialize, inspect
    from siftra.cnki.store import Store
    options = {**mysql_options, 'database': 'cnki_wo2_test'}
    db = connection(mysql_options, database=False)
    with db.cursor() as cur:
        cur.execute('CREATE DATABASE cnki_wo2_test CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
    db.close()
    db = connection(options)
    identity = initialize(db)
    assert inspect(db, identity)['status'] == 'ready'
    db.close()
    config = dict(raw_root=str(tmp_path / 'data'), index_path=str(tmp_path / 'mirror.sqlite'),
                  state_dir=str(tmp_path / 'state'), database_id=identity, mysql=options)
    source = tmp_path / 'source.jsonl'
    source.write_text(json.dumps(dict(title='SQL 学位论文', author='作者', advisors=['导师甲', '导师乙'],
                                     institution='示例大学', degree='doctoral', degree_year=2026)))
    store = Store(config)
    try:
        pipeline.import_mysql(store, source)
        patch = tmp_path / 'patch.json'
        patch.write_text(json.dumps(dict(paper_id=1, major='集成电路', references=[dict(text='站外参考文献')])))
        result = pipeline.enrich_mysql(store, patch)
        assert result['status'] == 'complete' and result['references'][0]['total'] == 1
        current = references.read(store, 1)
        version = current['version']
        assert current['state'] == 'complete' and current['items'][0]['target_kind'] == 'scholar'
        view = references.ReadView(config)
        try:
            assert references.read(view, 1)['version'] == version
            assert view.query('SELECT * FROM reference_state')[0]['total'] == 1
            assert view.query('SELECT * FROM reference_snapshots')[0]['version'] == version
            assert view.query('SELECT * FROM reference_items')[0]['target_kind'] == 'scholar'
            assert len(view.query('SELECT * FROM paper_advisors')) == 2
            assert view.query('SELECT DISTINCT major FROM paper_advisors') == [{'major': '集成电路'}]
        finally:
            view.close()
        references.ingest(store, 1, None, state='failed', error='source_failed')
        assert references.read(store, 1)['version'] == version
        view = references.ReadView(config)
        try:
            assert references.status(view, 1)['state'] == 'failed'
            assert references.read(view, 1)['items']
        finally:
            view.close()
        assert store.query('SELECT COUNT(*) AS n FROM cnki_reference_snapshots')[0]['n'] == 1
        assert store.paper(paper_id=1)['major'] == '集成电路'
    finally:
        store.close()


def test_existing_advisors_backfill(library):
    db = sqlite3.connect(library['index_path'])
    db.execute('DROP TABLE paper_advisors')
    db.commit()
    db.close()
    db = index.open_index(library['index_path'], database_id=library['database_id'])
    try:
        assert db.execute('SELECT COUNT(*) FROM paper_advisors').fetchone()[0] == 3
        db.commit()
    finally:
        db.close()


def test_confirmed_empty_does_not_need_foreign_indexes(store, tmp_path):
    store.config['reference_indexes'] = {'ieee': str(tmp_path / 'unavailable.sqlite')}
    result = write(store, [], state='no_data', expected_total=0, source_presence='present', empty_reason='zero_count')
    assert result['state'] == 'no_data'
    assert not (tmp_path / 'unavailable.sqlite').exists()


def test_blocked_reference_patch_is_partial_and_retains_existing(library, tmp_path):
    store = LocalStore(library)
    try:
        old = write(store, [{'text': 'Existing'}])
    finally:
        store.close()
    patch = tmp_path / 'patch.json'
    patch.write_text(json.dumps(dict(paper_id=1, reference_metadata=dict(state='blocked', error='access_blocked'))))
    result = pipeline.enrich_local(library, patch)
    assert result['status'] == 'partial' and result['references'][0]['version'] == old['version']
    view = references.ReadView(library)
    try:
        assert references.read(view, 1)['items'][0]['text'] == 'Existing'
    finally:
        view.close()


def test_linker_caches_paper_aliases_and_batch_links_and_mirrors(store, monkeypatch):
    with ReferenceLinker(store.config) as linker:
        trace = []
        linker.sources['cnki']['db'].set_trace_callback(trace.append)
        item = normalize_reference(dict(text='Thesis 1025002.nh'), 1)
        assert linker.link(item)['target_url'] == '/cnki/papers/2'
        assert not any('sqlite_master' in sql for sql in trace)

    write(store, [{'text': 'Ref A', 'doi': IEEE_DOI}])
    with shards.writer_lock(store.config):
        references.ingest(store, 2, [{'text': 'Ref B', 'arxiv_id': '2403.01234'}])
        references.ingest(store, 2, None, state='blocked', error='source_blocked')

    linker_inits = []
    real_linker = references.ReferenceLinker

    class TrackedLinker(real_linker):
        def __init__(self, config):
            linker_inits.append(True)
            super().__init__(config)

    mirrors = []
    many_calls = []
    real_many = store.many

    def tracked_many(sql, params):
        many_calls.append((sql, len(params)))
        return real_many(sql, params)

    monkeypatch.setattr(references, 'ReferenceLinker', TrackedLinker)
    monkeypatch.setattr(index, 'mirror_references', lambda s, ids=None: mirrors.append(list(ids or [])))
    monkeypatch.setattr(store, 'many', tracked_many)

    outcome = references.link_references(store)
    assert outcome['processed'] == 2
    assert len(linker_inits) == 1
    assert mirrors == [[1, 2]]
    assert references.status(store, 2)['state'] == 'blocked'

    many_calls.clear()
    with shards.writer_lock(store.config):
        references.ingest(store, 1, [{'text': 'Batched 1'}, {'text': 'Batched 2'}])
    assert any(sql.startswith('INSERT INTO cnki_references') and count == 2 for sql, count in many_calls)


def test_cnki_export_selects_explicit_columns(tmp_path):
    from siftra.cnki import export
    from contextlib import nullcontext

    queries = []

    class FakeStore:
        config = {'raw_root': str(tmp_path / 'data'), 'database_id': 'db-1', 'batch_size': 10}

        def transaction(self):
            return nullcontext()

        def query(self, sql, params=()):
            queries.append(sql)
            if sql.startswith('SELECT ') and params[0] == 0:
                return [{'id': 1, 'document': json.dumps({'cnki_id': 'C1', 'title': 'T'}), 'deleted': 0}]
            return []

        def checkpoint(self, job_id, checkpoint, count=0):
            pass

        def set_state(self, name, value):
            pass

    manifest = export.publish(FakeStore(), 'job-1')
    assert manifest['records'] == 1
    selects = [sql for sql in queries if sql.startswith('SELECT ')]
    assert selects and all('SELECT id,document,deleted FROM papers' in sql for sql in selects)

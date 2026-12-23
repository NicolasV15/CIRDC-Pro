"""Rebuildable local Chinese + English SQLite FTS5 index for CNKI theses."""
import json
import sqlite3
import time
from pathlib import Path

from .cjk import fts_expression, index_text, parse_query
from .ic_taxonomy import classify_ic_tracks, classify_institution
from .model import encode, split_list
from .native_attrs import (
    FLAG_FIELDS,
    extract_native_flags,
    normalize_date,
    parse_file_size_kb,
    parse_float_metric,
    parse_funds,
    parse_int_metric,
    parse_pages_and_count,
)
from .schema import REFERENCE_COLUMNS, SQLITE_DDL, SQLITE_DOCUMENT_COLUMNS, SQLITE_NATIVE_COLUMNS

FTS_COLUMNS = ('title', 'author', 'advisor', 'institution', 'major', 'keywords', 'abstract', 'clc')


def open_index(path, *, readonly=False, database_id=None):
    path = Path(path).expanduser().resolve()
    if readonly:
        if not path.is_file():
            raise ValueError('CNKI metadata index is not initialized')
        return sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=20)
    if path.is_file() and path.stat().st_size:
        probe = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
        try:
            names = {row[0] for row in probe.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if names and not {'identity', 'documents', 'metadata_fts'}.issubset(names):
                raise ValueError('incompatible_cnki_index')
            if names and database_id is not None:
                rows = probe.execute('SELECT database_id FROM identity').fetchall()
                if rows != [(database_id,)]:
                    raise ValueError('CNKI index belongs to another database')
        finally:
            probe.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    try:
        _initialize_index(db)
    except BaseException:
        db.close()
        raise
    return db


def _initialize_index(db):
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    db.executescript('''
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS identity(
            singleton INTEGER PRIMARY KEY,
            database_id TEXT NOT NULL,
            schema_version INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS documents(
            id INTEGER PRIMARY KEY,
            cnki_id TEXT NOT NULL UNIQUE,
            db_code TEXT NOT NULL,
            filename TEXT NULL,
            degree TEXT NOT NULL,
            title TEXT NOT NULL,
            title_en TEXT NULL,
            author TEXT NULL,
            advisors TEXT NULL,
            institution TEXT NULL,
            major TEXT NULL,
            degree_year INTEGER NULL,
            clc_codes TEXT NULL,
            keywords TEXT NULL,
            abstract TEXT NULL,
            abstract_en TEXT NULL,
            doi TEXT NULL,
            cnki_url TEXT NULL,
            document TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            deleted INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS docs_year ON documents(degree_year DESC, id DESC);
        CREATE INDEX IF NOT EXISTS docs_degree_year ON documents(degree, degree_year DESC, id DESC);
        CREATE INDEX IF NOT EXISTS docs_institution ON documents(institution, degree_year DESC, id DESC);
        CREATE INDEX IF NOT EXISTS docs_major ON documents(major, degree_year DESC, id DESC);
        CREATE INDEX IF NOT EXISTS docs_filename ON documents(filename);
        CREATE VIRTUAL TABLE IF NOT EXISTS metadata_fts USING fts5(
            title, author, advisor, institution, major, keywords, abstract, clc,
            tokenize='unicode61 remove_diacritics 2'
        );
    ''')
    with db:
        columns = {row[1] for row in db.execute('PRAGMA table_info(documents)')}
        added = SQLITE_DOCUMENT_COLUMNS.keys() - columns
        for name, declaration in SQLITE_DOCUMENT_COLUMNS.items():
            if name in added:
                db.execute(f'ALTER TABLE documents ADD COLUMN {name} {declaration}')
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        advisors_present = 'paper_advisors' in names
        taxonomy_tables = {'paper_institution_tiers', 'paper_ic_tracks'}
        for statement in SQLITE_DDL.split(';'):
            if statement.strip():
                db.execute(statement)
        if added & SQLITE_NATIVE_COLUMNS.keys() or not advisors_present:
            for row_id, document, deleted in db.execute('SELECT id,document,deleted FROM documents'):
                doc = json.loads(document)
                _update_native(db, row_id, doc)
                _update_metadata_fts(db, row_id, doc, bool(deleted))
                if not advisors_present:
                    _update_advisors(db, row_id, doc, bool(deleted))
        if not taxonomy_tables.issubset(names) or db.execute("""
            SELECT EXISTS(SELECT 1 FROM documents WHERE deleted=0)
                AND NOT EXISTS(SELECT 1 FROM paper_institution_tiers)
                AND NOT EXISTS(SELECT 1 FROM paper_ic_tracks)
        """).fetchone()[0]:
            for row_id, document, institution, unit_code in db.execute(
                'SELECT id,document,institution,unit_code FROM documents WHERE deleted=0'
            ):
                doc = json.loads(document)
                doc['institution'] = doc.get('institution') or institution
                doc['unit_code'] = doc.get('unit_code') or unit_code
                _update_taxonomy(db, row_id, doc)
        db.execute("INSERT INTO metadata_fts(metadata_fts, rank) VALUES('rank', 'bm25(10, 4, 3, 4, 4, 6, 1, 5)')")


def bind_index(db, identity):
    rows = db.execute('SELECT database_id FROM identity').fetchall()
    if rows and rows != [(identity,)]:
        raise ValueError('CNKI index belongs to another database')
    db.execute('INSERT OR IGNORE INTO identity(singleton, database_id, schema_version) VALUES (1, ?, 1)', (identity,))
    db.commit()


def _upsert_index_row(db, row_id, doc, content_hash, deleted=False):
    advisors = '; '.join(doc.get('advisors') or [])
    clc = '; '.join(doc.get('clc_codes') or [])
    kw_list = list(doc.get('keywords') or []) + [
        k for k in (doc.get('keywords_en') or []) if k not in (doc.get('keywords') or [])
    ]
    keywords = '; '.join(kw_list)
    db.execute(
        '''INSERT INTO documents(
           id, cnki_id, db_code, filename, degree, title, title_en, author, advisors,
           institution, major, degree_year, clc_codes, keywords, abstract, abstract_en,
           doi, cnki_url, document, content_hash, deleted
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
          cnki_id=excluded.cnki_id,db_code=excluded.db_code,filename=excluded.filename,degree=excluded.degree,
          title=excluded.title,title_en=excluded.title_en,author=excluded.author,advisors=excluded.advisors,
          institution=excluded.institution,major=excluded.major,degree_year=excluded.degree_year,
          clc_codes=excluded.clc_codes,keywords=excluded.keywords,abstract=excluded.abstract,
          abstract_en=excluded.abstract_en,doi=excluded.doi,cnki_url=excluded.cnki_url,
          document=excluded.document,content_hash=excluded.content_hash,deleted=excluded.deleted''',
        (
            row_id, doc['cnki_id'], doc.get('db_code') or 'CDMD', doc.get('filename'),
            doc.get('degree') or 'unknown', doc.get('title') or '', doc.get('title_en'),
            doc.get('author'), advisors or None, doc.get('institution'), doc.get('major'),
            doc.get('degree_year'), clc or None, keywords or None, doc.get('abstract'),
            doc.get('abstract_en'), doc.get('doi'), doc.get('cnki_url'), encode(doc),
            content_hash, int(bool(deleted)),
        ),
    )
    extra = ('kns_filename', 'unit_code', 'issue_code', 'dedup_fingerprint', 'abstract_state', 'keywords_state')
    db.execute('UPDATE documents SET ' + ','.join(key + '=?' for key in extra) + ' WHERE id=?',
               (*(doc.get(key) for key in extra), row_id))
    _update_native(db, row_id, doc)
    _update_advisors(db, row_id, doc, deleted)
    _update_taxonomy(db, row_id, doc, deleted)
    _update_metadata_fts(db, row_id, doc, deleted)


def _update_native(db, row_id, doc):
    flags = extract_native_flags(doc)
    fund, _, fund_level = parse_funds(doc.get('fund'), doc.get('funds'))
    _, page_count = parse_pages_and_count(doc.get('pages'), doc.get('page_count'))
    attrs = {key: doc.get(key) for key in SQLITE_NATIVE_COLUMNS}
    attrs.update(
        quote_count=parse_int_metric(doc.get('quote_count')),
        download_count=parse_int_metric(doc.get('download_count')),
        pcsi=parse_float_metric(doc.get('pcsi')),
        fund_level=doc.get('fund_level') or fund_level,
        has_fund=int(bool(fund or doc.get('fund_level'))),
        publish_date=normalize_date(doc.get('publish_date')),
        page_count=page_count,
        file_size_kb=parse_file_size_kb(doc.get('file_size_kb', doc.get('file_size'))),
    )
    attrs.update({name: int(flag in flags) for flag, name in FLAG_FIELDS.items()})
    db.execute('UPDATE documents SET ' + ','.join(key + '=?' for key in attrs) + ' WHERE id=?',
               (*attrs.values(), row_id))


def _update_metadata_fts(db, row_id, doc, deleted):
    db.execute('DELETE FROM metadata_fts WHERE rowid=?', (row_id,))
    if deleted:
        return
    title = ' '.join(filter(None, (doc.get('title'), doc.get('title_en'))))
    abstract = ' '.join(filter(None, (doc.get('abstract'), doc.get('abstract_en'))))
    major = ' '.join(filter(None, (doc.get(key) for key in ('major', 'album', 'special_topic', 'sub_topic', 'degree_type'))))
    fund, _, _ = parse_funds(doc.get('fund'), doc.get('funds'))
    keywords = split_list(doc.get('keywords')) + split_list(doc.get('keywords_en'))
    fields = (title, doc.get('author') or '', ' '.join(split_list(doc.get('advisors'))),
              doc.get('institution') or '', major, ' '.join(dict.fromkeys([*keywords, fund or ''])),
              abstract, ' '.join(split_list(doc.get('clc_codes'))))
    db.execute(
        '''INSERT INTO metadata_fts(rowid, title, author, advisor, institution, major, keywords, abstract, clc)
           VALUES (?,?,?,?,?,?,?,?,?)''',
        (row_id, *(index_text(field) for field in fields)),
    )


def build(store, job_id):
    """Incrementally index dirty CNKI rows from MySQL into local SQLite FTS5."""
    db = open_index(store.config['index_path'], database_id=store.config['database_id'])
    bind_index(db, store.config['database_id'])
    with store.transaction():
        store.query("UPDATE jobs SET status='running' WHERE id=%s", (job_id,))
    try:
        while True:
            rows = store.query(
                'SELECT id, document, content_hash, deleted FROM papers WHERE index_dirty=1 ORDER BY id LIMIT %s',
                (int(store.config.get('batch_size', 250)),),
            )
            store.db.commit()
            if not rows:
                break
            with db:
                for row in rows:
                    doc = json.loads(row['document'])
                    _upsert_index_row(db, row['id'], doc, row['content_hash'], bool(row['deleted']))
            with store.transaction():
                for offset in range(0, len(rows), 500):
                    chunk = rows[offset:offset + 500]
                    pairs = ','.join(['(%s,%s)'] * len(chunk))
                    params = tuple(val for row in chunk for val in (row['id'], row['content_hash']))
                    store.query(
                        f'UPDATE papers SET index_dirty=0 WHERE (id,content_hash) IN ({pairs})',
                        params,
                    )
                store.checkpoint(job_id, {'last_id': rows[-1]['id']}, len(rows))
            time.sleep(float(store.config.get('batch_sleep', 0.02)))
        total = db.execute('SELECT COUNT(*) FROM documents WHERE deleted=0').fetchone()[0]
        with db:
            for table, columns in (
                ('paper_aliases', ('alias_kind', 'alias_value', 'paper_id')),
                ('manifests', ('path', 'shard_id', 'sha256', 'digest', 'record_count', 'coverage_status', 'expected_total')),
                ('paper_files', ('path', 'paper_id', 'ordinal')),
                *REFERENCE_COLUMNS.items(),
            ):
                rows = store.query('SELECT ' + ','.join(columns) + ' FROM ' + table)
                db.execute('DELETE FROM ' + table)
                db.executemany('INSERT INTO ' + table + '(' + ','.join(columns) + ') VALUES (' +
                               ','.join(['?'] * len(columns)) + ')',
                               [tuple(_sqlite_value(row[key]) for key in columns) for row in rows])
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        with store.transaction():
            store.query("UPDATE jobs SET status='complete',completed_at=CURRENT_TIMESTAMP WHERE id=%s", (job_id,))
            store.set_state('index', {'job_id': job_id, 'path': store.config['index_path'], 'documents': total})
        return {'status': 'complete', 'documents': total}
    finally:
        db.close()


def build_local(index_path, database_id, normalized_items):
    """Apply the same alias and quality contract as the MySQL store."""
    from .store import LocalStore
    store = LocalStore({'index_path': index_path, 'database_id': database_id})
    processed = 0
    try:
        with store.transaction():
            for item in normalized_items:
                store.upsert(item, 'local-import')
                processed += 1
        total = store.query('SELECT COUNT(*) AS n FROM documents WHERE deleted=0')[0]['n']
        return {'status': 'complete', 'processed': processed, 'documents': total, 'database_id': database_id}
    finally:
        store.close()


def search(config, query, limit=20, *, field=None, terms='expand'):
    if not query.strip() or not 1 <= limit <= 100:
        raise ValueError('A search query and a limit between 1 and 100 are required')
    if field is not None and field not in FTS_COLUMNS:
        raise ValueError('Invalid CNKI search field')
    db = open_index(config['index_path'], readonly=True)
    try:
        identity = db.execute('SELECT database_id FROM identity').fetchall()
        if identity != [(config['database_id'],)]:
            raise ValueError('Index identity mismatch')
        groups = parse_query(query, terms=terms)
        expr = fts_expression(groups, field=field)
        rows = db.execute(
            '''SELECT d.id, d.cnki_id, d.degree, d.title, d.author, d.advisors,
                      d.institution, d.major, d.degree_year, d.keywords, d.abstract
               FROM metadata_fts f
               JOIN documents d ON d.id = f.rowid
               WHERE metadata_fts MATCH ? AND d.deleted = 0
               ORDER BY bm25(metadata_fts) ASC, d.degree_year DESC, d.id DESC
               LIMIT ?''',
            (expr, limit),
        ).fetchall()
        cols = ('paper_id', 'cnki_id', 'degree', 'title', 'author', 'advisors',
                'institution', 'major', 'degree_year', 'keywords', 'abstract')
        return {'scope': 'metadata', 'results': [dict(zip(cols, r)) for r in rows]}
    finally:
        db.close()


def _sqlite_value(value):
    from datetime import datetime
    return value.isoformat(sep=' ') if isinstance(value, datetime) else value


def _update_taxonomy(db, paper_id, doc, deleted=False):
    db.execute('DELETE FROM paper_institution_tiers WHERE paper_id=?', (paper_id,))
    db.execute('DELETE FROM paper_ic_tracks WHERE paper_id=?', (paper_id,))
    if deleted:
        return
    institution = classify_institution(doc.get('institution'), doc.get('unit_code'))
    db.executemany('INSERT INTO paper_institution_tiers(paper_id,inst_key,tier_key) VALUES(?,?,?)',
                   ((paper_id, institution['inst_key'], tier) for tier in institution['tiers']))
    db.executemany('INSERT INTO paper_ic_tracks(paper_id,track_key,is_primary,score) VALUES(?,?,?,?)',
                   ((paper_id, track['key'], track['is_primary'], track['score'])
                    for track in classify_ic_tracks(doc)))


def _update_advisors(db, paper_id, doc, deleted=False):
    db.execute('DELETE FROM paper_advisors WHERE paper_id=?', (paper_id,))
    if not deleted:
        db.executemany('INSERT INTO paper_advisors(paper_id,advisor_name,advisor_order,institution,unit_code,major,degree,degree_year) '
                       'VALUES (?,?,?,?,?,?,?,?)',
                       [(paper_id, name, order, doc.get('institution'), doc.get('unit_code'), doc.get('major'),
                         doc.get('degree') or 'unknown', doc.get('degree_year'))
                        for order, name in enumerate(split_list(doc.get('advisors')), 1)])


def mirror_references(store, paper_ids=None):
    if store.is_local:
        return
    if paper_ids is not None and not paper_ids:
        return
    ids = list(dict.fromkeys(paper_ids)) if paper_ids is not None else None
    db = open_index(store.config['index_path'], database_id=store.config['database_id'])
    try:
        bind_index(db, store.config['database_id'])
        with db:
            for table, columns in REFERENCE_COLUMNS.items():
                col_list = ','.join(columns)
                insert_sql = ('INSERT INTO ' + table + '(' + col_list + ') VALUES (' +
                              ','.join(['?'] * len(columns)) + ')')
                if ids is None:
                    rows = store.query('SELECT ' + col_list + ' FROM ' + table)
                    db.execute('DELETE FROM ' + table)
                    db.executemany(insert_sql, [tuple(_sqlite_value(row[key]) for key in columns) for row in rows])
                else:
                    for offset in range(0, len(ids), 500):
                        chunk = tuple(ids[offset:offset + 500])
                        mysql_clause = ' WHERE paper_id IN (' + ','.join(['%s'] * len(chunk)) + ')'
                        sqlite_clause = ' WHERE paper_id IN (' + ','.join(['?'] * len(chunk)) + ')'
                        rows = store.query('SELECT ' + col_list + ' FROM ' + table + mysql_clause, chunk)
                        db.execute('DELETE FROM ' + table + sqlite_clause, chunk)
                        if rows:
                            db.executemany(insert_sql, [tuple(_sqlite_value(row[key]) for key in columns) for row in rows])
    finally:
        db.close()

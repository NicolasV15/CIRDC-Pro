import base64
import fcntl
import hashlib
import json
import re
import shutil
import sqlite3
import time
import threading
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import closing
from datetime import datetime, timezone
from html import unescape
from .settings import (WRITER_BUSY_TIMEOUT, cleanup, connect, managed, mysql_transaction,
                       retry_database, sqlite_busy, sqlite_transaction, state_dir, transient_database_error)
from .venues import parse_venue_any, add_filter as add_venue_filter
from .query import article_number, describe, fts_expression, ieee_doi_fallback_target, normalize_doi, parse, tokens


FTS_COLUMNS = 'title,authors,keywords,abstract'
FTS_TOKENIZER = "tokenize='unicode61 remove_diacritics 2'"
FTS_CANDIDATE_LIMIT = 32


def now():
    return datetime.now(timezone.utc).isoformat()


def plain(value):
    return unescape(re.sub(r'<[^>]*>', '', str(value or ''))).strip()


def initialize(db):
    required = {'docs_group_year', 'docs_abstract_year', 'docs_keywords_year', 'docs_venue_cover', 'docs_facets_by_id'}
    existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='docs'").fetchone() and not required.issubset(existing):
        save_meta(db, phase='upgrading')
        db.commit()
        print(json.dumps({'phase': 'upgrading', 'new_indexes': len(required - existing)}), flush=True)
    db.executescript(f'''
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS venue_members(
      kind TEXT NOT NULL,series TEXT NOT NULL,member TEXT NOT NULL,PRIMARY KEY(kind,series,member));
    CREATE INDEX IF NOT EXISTS venue_members_member ON venue_members(member,kind,series);
    CREATE INDEX IF NOT EXISTS venue_members_series ON venue_members(series,member);
    CREATE TABLE IF NOT EXISTS docs(
      id INTEGER PRIMARY KEY, number TEXT UNIQUE NOT NULL, doi TEXT NOT NULL,
      title TEXT NOT NULL, authors TEXT NOT NULL, keywords TEXT NOT NULL, abstract TEXT NOT NULL,
      year INTEGER NOT NULL, kind TEXT NOT NULL, venue TEXT NOT NULL, publication TEXT NOT NULL,
      abstract_state TEXT NOT NULL, keywords_state TEXT NOT NULL, updated TEXT NOT NULL,
      order_number TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS docs_year ON docs(year DESC,order_number DESC);
    CREATE INDEX IF NOT EXISTS docs_venue ON docs(venue,year DESC,order_number DESC);
    CREATE INDEX IF NOT EXISTS docs_kind ON docs(kind,year DESC,order_number DESC);
    CREATE INDEX IF NOT EXISTS docs_doi ON docs(doi);
    CREATE INDEX IF NOT EXISTS docs_group_year ON docs(
      (CASE WHEN kind IN ('Journals','Magazines','Early Access Articles') THEN 'Journals' ELSE kind END),
      year DESC,order_number DESC,number DESC,abstract_state,keywords_state,venue);
    CREATE INDEX IF NOT EXISTS docs_abstract_year ON docs(
      abstract_state,year DESC,order_number DESC,number DESC,keywords_state,kind,venue);
    CREATE INDEX IF NOT EXISTS docs_keywords_year ON docs(
      keywords_state,year DESC,order_number DESC,number DESC,abstract_state,kind,venue);
    CREATE INDEX IF NOT EXISTS docs_venue_cover ON docs(
      venue,year DESC,order_number DESC,number DESC,kind,abstract_state,keywords_state);
    CREATE INDEX IF NOT EXISTS docs_facets_by_id ON docs(
      id,kind,venue,year,abstract_state,keywords_state,order_number,number);
    CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5({FTS_COLUMNS},
      content='docs',content_rowid='id',{FTS_TOKENIZER});
    CREATE TRIGGER IF NOT EXISTS docs_ai AFTER INSERT ON docs BEGIN
      INSERT INTO search(rowid,title,authors,keywords,abstract)
      VALUES(new.id,new.title,new.authors,new.keywords,new.abstract); END;
    CREATE TRIGGER IF NOT EXISTS docs_ad AFTER DELETE ON docs BEGIN
      INSERT INTO search(search,rowid,title,authors,keywords,abstract)
      VALUES('delete',old.id,old.title,old.authors,old.keywords,old.abstract); END;
    CREATE TRIGGER IF NOT EXISTS docs_au AFTER UPDATE ON docs BEGIN
      INSERT INTO search(search,rowid,title,authors,keywords,abstract)
      VALUES('delete',old.id,old.title,old.authors,old.keywords,old.abstract);
      INSERT INTO search(rowid,title,authors,keywords,abstract)
      VALUES(new.id,new.title,new.authors,new.keywords,new.abstract); END;
    ''')
    db.execute("INSERT INTO search(search,rank) VALUES('rank','bm25(8,3,5,1)')")
    for name in required - existing:
        db.execute('ANALYZE ' + name)
    db.commit()

    from .authors import initialize as initialize_authors
    initialize_authors(db)


def metadata(db):
    return {r['key']: json.loads(r['value']) for r in db.execute('SELECT * FROM meta')}


def publication_year_range(db):
    # Separate boundary lookups use docs_year without scanning every document.
    first = db.execute('SELECT year FROM docs WHERE year BETWEEN 1800 AND 2200 ORDER BY year LIMIT 1').fetchone()
    last = db.execute('SELECT year FROM docs WHERE year BETWEEN 1800 AND 2200 ORDER BY year DESC LIMIT 1').fetchone()
    return {'min': first[0] if first else None, 'max': last[0] if last else None}


def validate_year_range(params):
    years = {}
    for key in ('year_from', 'year_to'):
        if params.get(key):
            year = int(params[key])
            if not 1800 <= year <= 2200:
                raise ValueError('Year must be between 1800 and 2200')
            years[key] = year
    if len(years) == 2 and years['year_from'] > years['year_to']:
        raise ValueError('Start year must not be later than end year')
    return years


def save_meta(db, **values):
    db.executemany('INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                   [(k, json.dumps(v, default=str)) for k, v in values.items()])


def project(row):
    record = json.loads(row['data']) if isinstance(row['data'], str) else row['data']
    words = record.get('keywords') or {}
    if not isinstance(words, dict):
        from ..model import keywords
        words = keywords(words)
    year = str(record.get('publicationYear', ''))
    number = str(row['number'])
    return (number, str(record.get('doi') or '').strip().lower(), plain(record.get('articleTitle')),
            '; '.join(plain(a.get('preferredName') or ' '.join(str(a.get(k) or '') for k in ['firstName', 'lastName']))
                      for a in record.get('authors', []) if isinstance(a, dict)),
            ' '.join(plain(w) for values in words.values() if isinstance(values, list) for w in values),
            plain(record.get('abstract')), int(year) if year.isdigit() else 0,
            str(record.get('articleContentType') or ''), str(record.get('publicationNumber') or ''),
            plain(record.get('publicationTitle')), row['abstract_state'], row['keywords_state'],
            str(row.get('updated_at') or ''), number.zfill(64))


COLUMNS = 'number,doi,title,authors,keywords,abstract,year,kind,venue,publication,abstract_state,keywords_state,updated,order_number'
UPSERT = ('INSERT INTO docs(' + COLUMNS + ') VALUES(' + ','.join('?' for _ in range(14)) + ') '
          'ON CONFLICT(number) DO UPDATE SET ' + ','.join(c + '=excluded.' + c for c in COLUMNS.split(',')[1:]))


def put_rows(db, rows):
    db.executemany(UPSERT, [project(r) for r in rows])
    from .authors import sync_rows
    sync_rows(db, rows)


def refresh_overview(config, db):
    from ..engine import Service
    def read(store):
        summary = Service(store.config, store=store).summary()
        venues = store.execute('SELECT kind,COUNT(*) AS n FROM venues GROUP BY kind')
        definitions = store.execute('SELECT kind,number,data FROM venues')
        queue = store.execute('SELECT COUNT(*) AS n,MIN(changed_at) AS oldest FROM web_index_queue')[0]
        return summary, venues, definitions, queue
    summary, venues, definitions, queue = mysql_transaction(config, 'index.overview.read', read, snapshot=True)
    members = []
    for venue in definitions:
        data = json.loads(venue['data'])
        members.append((venue['kind'], venue['number'], venue['number']))
        for history in data.get('titleHistory', []):
            if isinstance(history, dict) and history.get('publicationNumber'):
                members.append((venue['kind'], venue['number'], str(history['publicationNumber'])))
    def write():
        db.executemany('INSERT OR IGNORE INTO venue_members(kind,series,member) VALUES(?,?,?)', members)
        save_meta(db, overview={**summary, 'venues': venues, 'sampled_at': now()},
                  backlog=queue['n'], oldest_event=str(queue['oldest']) if queue['oldest'] else None,
                  checked_at=now())
    sqlite_transaction(db, 'index.overview.write', write)


def consume(config, db, limit=500):
    # Read the event version and current record in a single database snapshot.
    def read(store):
        events = store.execute('SELECT number,token FROM web_index_queue ORDER BY changed_at,number LIMIT %s', (limit,))
        numbers = [e['number'] for e in events]
        rows = (store.execute('SELECT * FROM papers WHERE number IN (' + ','.join(['%s'] * len(numbers)) + ')', numbers)
                if numbers else [])
        return events, rows
    events, rows = mysql_transaction(config, 'index.queue.read', read, snapshot=True)
    if not events:
        return 0
    numbers = [e['number'] for e in events]
    def write():
        put_rows(db, rows)
        present = {r['number'] for r in rows}
        db.executemany('DELETE FROM docs WHERE number=?', [(n,) for n in numbers if n not in present])
        save_meta(db, synced_at=now())
    sqlite_transaction(db, 'index.queue.write', write)
    # A newer event must survive acknowledgement of this version.
    mysql_transaction(config, 'index.queue.ack', lambda store: store.many(
        'DELETE FROM web_index_queue WHERE number=%s AND token=%s', [(e['number'], e['token']) for e in events]))
    return len(events)


def initialize_indexing(config):
    """Prepare capture using setup credentials, without starting an index worker."""
    from ..store import Store
    from .capture import install, require_ready
    with closing(Store(config)) as store:
        store.migrate()
        install(store)
        store.execute("INSERT INTO web_settings(name,value) VALUES('index_enabled','1') "
                      "ON DUPLICATE KEY UPDATE value='1'")
        store.db.commit()
        require_ready(store)
        store.db.commit()
    return {'status': 'ready', 'capture_version': 2}


def run_index(config, max_rows=None, once=False):
    with managed((state_dir() / 'index.lock').open('a')) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another search indexer is running') from None
        with managed(retry_database('index.open', lambda: connect(
                'search.sqlite', busy_timeout=WRITER_BUSY_TIMEOUT))) as db:
            return _run_index(config, db, max_rows, once)


def _run_index(config, db, max_rows, once):
    def write_meta(**values):
        sqlite_transaction(db, 'index.metadata', lambda: save_meta(db, **values))

    try:
        db.execute('PRAGMA cache_size=-524288')
        from .capture import require_ready, seed_missed
        mysql_transaction(config, 'index.capture.check', require_ready)
        retry_database('index.initialize', lambda: initialize(db), rollback=db.rollback)
        meta = retry_database('index.metadata.read', lambda: metadata(db))
        if meta.get('capture_seeded_version') != 1:
            retry_database('index.capture.seed', lambda: mysql_transaction(
                config, 'index.capture.seed', lambda store: seed_missed(config, store, db, metadata(db))),
                rollback=db.rollback, retry_if=sqlite_busy)
            meta = retry_database('index.metadata.read', lambda: metadata(db))
        processed = 0
        last_report = time.monotonic()
        last_refresh = 0
        if meta.get('phase') != 'ready':
            last = meta.get('last_number', '')
            indexed = meta.get('indexed', 0)
            refresh_overview(config, db)
            last_refresh = time.monotonic()
            write_meta(phase='building', started_at=meta.get('started_at') or now())
            while True:
                if shutil.disk_usage(state_dir()).free < 20 * 1024**3:
                    raise OSError('Search index paused: less than 20 GiB free on the index volume')
                batch = min(1000, max_rows - processed) if max_rows is not None else 1000
                if batch <= 0:
                    return {'phase': 'building', 'indexed': indexed}
                rows = mysql_transaction(config, 'index.scan.read', lambda store, last=last, batch=batch: store.execute(
                    'SELECT * FROM papers WHERE number>%s ORDER BY number LIMIT %s', (last, batch)), snapshot=True)
                if not rows:
                    break
                def write_batch(rows=rows, indexed=indexed):
                    put_rows(db, rows)
                    save_meta(db, last_number=rows[-1]['number'], indexed=indexed + len(rows), checked_at=now())
                sqlite_transaction(db, 'index.scan.write', write_batch)
                last = rows[-1]['number']
                indexed += len(rows)
                processed += len(rows)
                if time.monotonic() - last_report > 10:
                    print(json.dumps({'phase': 'building', 'indexed': indexed, 'last_number': last}), flush=True)
                    last_report = time.monotonic()
                if time.monotonic() - last_refresh > 60:
                    refresh_overview(config, db)
                    last_refresh = time.monotonic()
            write_meta(phase='catching_up')
            while consume(config, db):
                pass
            count = db.execute('SELECT COUNT(*) FROM docs').fetchone()[0]
            write_meta(phase='ready', indexed=count, completed_at=now(), error=None)
        while True:
            changed = consume(config, db)
            from .authors import backfill_step
            author_progress = backfill_step(config, db)
            if author_progress and time.monotonic() - last_report > 10:
                current = metadata(db)
                print(json.dumps({'phase': 'author_backfill', 'papers': current.get('authors_papers_seen', 0),
                                  'signatures': current.get('authors_signatures_seen', 0)}), flush=True)
                last_report = time.monotonic()
            if time.monotonic() - last_refresh > 60:
                refresh_overview(config, db)
                write_meta(indexed=db.execute('SELECT COUNT(*) FROM docs').fetchone()[0], error=None)
                last_refresh = time.monotonic()
            if once:
                return metadata(db)
            if not changed and not author_progress:
                time.sleep(2)
    except BaseException as error:
        rolled_back = cleanup(db, 'rollback')
        try:
            if rolled_back and not transient_database_error(error):
                save_meta(db, error=type(error).__name__, checked_at=now())
                db.commit()
        except BaseException:
            cleanup(db, 'rollback')
        raise


def filter_clauses(db, params, years, venue_any, *, exact_identifier=False):
    """Metadata filters shared by every search view; `d` is the docs table."""
    clauses, args = [], []
    from .authors import add_filter
    author_filtered = add_filter(db, params, clauses, args, exact_identifier=exact_identifier)
    if params.get('venue'):
        clauses.append('d.venue IN (SELECT member FROM venue_members WHERE series=? UNION SELECT ?)')
        args.extend([str(params['venue']), str(params['venue'])])
    add_venue_filter(venue_any, clauses, args)
    for key in ('kind', 'abstract_state', 'keywords_state'):
        if params.get(key):
            if key == 'kind':
                clauses.append("(CASE WHEN d.kind IN ('Journals','Magazines','Early Access Articles') THEN 'Journals' ELSE d.kind END)=?")
                args.append(str(params[key]))
            else:
                clauses.append('d.' + key + '=?'); args.append(str(params[key]))
    for key, op in [('year_from', '>='), ('year_to', '<=')]:
        if key in years:
            clauses.append('d.year' + op + '?'); args.append(years[key])
    filtered = author_filtered or bool(venue_any) or any(params.get(k) for k in ('kind', 'venue', 'year_from', 'year_to', 'abstract_state', 'keywords_state'))
    return clauses, args, author_filtered, filtered


def interpret(params, field):
    """Exact lookups first, then FTS groups with optional equivalent-alias expansion."""
    query = str(params.get('q') or '').strip()
    terms = params.get('terms') or 'expand'
    if terms not in ('expand', 'exact'):
        raise ValueError('Invalid term mode')
    if not query:
        return {'terms': terms}
    number = article_number(query, allow_bare=field != 'authors')
    if number:
        return {'terms': terms, 'number': number}
    doi = normalize_doi(query)
    if doi:
        return {'terms': terms, 'doi': doi}
    if field == 'authors':
        return {'terms': terms}
    groups = parse(query, terms)
    if not groups:
        raise ValueError('Enter a searchable word')
    return {'terms': terms, 'groups': groups}


def ieee_doi_number_match(db, understood, filters, filter_args):
    doi = understood.get('doi')
    target = ieee_doi_fallback_target(doi) if doi else None
    if target is None:
        return None
    number, year = target
    clause = "d.number=? AND d.doi=''"
    values = [number]
    if year is not None:
        clause += ' AND d.year BETWEEN ? AND ?'
        values.extend((year - 1, year + 1))
    where = ''.join(' AND ' + condition for condition in filters)
    if not db.execute('SELECT 1 FROM docs d WHERE ' + clause + where, (*values, *filter_args)).fetchone():
        return None
    if db.execute('SELECT 1 FROM docs d WHERE d.doi=? LIMIT 1', (doi,)).fetchone():
        return None
    understood.update(match_reason='ieee_doi_number_fallback', fallback_number=number)
    return clause, values


def small_match_set(db, groups, field, filters, filter_args, expression):
    """Check the original FTS expression on a small, exhaustive candidate set."""
    words = sorted((g for g in groups if g['kind'] == 'word'), key=lambda g: len(g['text']), reverse=True)
    if len(words) < 3:
        return None
    candidates = db.execute(
        'SELECT rowid FROM search WHERE search MATCH ? LIMIT ?',
        (fts_expression(words[:3], field), FTS_CANDIDATE_LIMIT + 1),
    ).fetchall()
    if not candidates:
        return []
    if len(candidates) > FTS_CANDIDATE_LIMIT:
        return None

    # Each selected word is mandatory in the original expression. Retokenize only
    # these candidates with the same columns and tokenizer to check all remaining
    # words, phrases and aliases without walking their corpus-wide posting lists.
    db.execute(f'CREATE VIRTUAL TABLE temp.candidate_search USING fts5({FTS_COLUMNS},{FTS_TOKENIZER})')
    placeholders = ','.join('?' for _ in candidates)
    where = ' AND '.join([f'd.id IN ({placeholders})', *filters])
    db.execute(f'INSERT INTO candidate_search(rowid,{FTS_COLUMNS}) '
               f'SELECT d.id,{FTS_COLUMNS} FROM docs d WHERE {where}',
               (*[row[0] for row in candidates], *filter_args))
    return [row[0] for row in db.execute('SELECT rowid FROM candidate_search WHERE candidate_search MATCH ?',
                                          (expression,))]


def demotion_filter(db, demoted, use_fts, title_words, *, title_column):
    numbers = 'SELECT value FROM json_each(?)'
    membership = ('+search.rowid IN (SELECT id FROM docs WHERE number IN (' + numbers + '))'
                  if use_fts else 'd.number IN (' + numbers + ')')
    if title_words:
        db.create_function('exact_search_title', 1, lambda title: tokens(title) == title_words, deterministic=True)
        membership = f'CASE WHEN {membership} THEN NOT exact_search_title({title_column}) ELSE 0 END'
    return membership, json.dumps(sorted(demoted))


def page_boundary(ranked, position):
    if ranked:
        clause = '(search.rank>? OR (search.rank=? AND search.rowid>?))'
        return clause, (float(position['rank']), float(position['rank']), int(position['index_id']))
    clause = '(d.year,d.order_number,d.number)<(?,?,?)'
    return clause, (int(position['year']), str(position['order_number']), str(position['number']))


def _demotion_token(demoted, token):
    return token or (hashlib.sha256(json.dumps(sorted(demoted)).encode()).hexdigest() if demoted else '')


def _search_uncached(params, *, demoted=None, include_tier=False, demotion_token=''):
    totals = params.get('totals', 'include')
    if totals not in ('include', 'defer', 'only'):
        raise ValueError('Invalid totals mode')
    years = validate_year_range(params)
    with closing(connect('search.sqlite', read_only=True)) as db:
        db.execute('BEGIN')
        meta = metadata(db)
        query = str(params.get('q') or '').strip()
        if len(query) > 200:
            raise ValueError('Search is limited to 200 characters')
        size = max(1, min(100, int(params.get('limit', 25))))
        field = params.get('field', 'all')
        if field not in ('all', 'title', 'authors', 'keywords', 'abstract'):
            raise ValueError('Invalid search field')
        order = params.get('sort', 'relevance' if query else 'year')
        if order not in ('relevance', 'year'):
            raise ValueError('Invalid sort order')
        venue_any = parse_venue_any(params.get('venue_any'))
        understood = interpret(params, field)
        use_fts = 'groups' in understood
        clauses, args = [], []
        if understood.get('number'):
            clauses.append('d.number=?'); args.append(understood['number'])
        elif understood.get('doi'):
            clauses.append('d.doi=?'); args.append(understood['doi'])
        elif use_fts:
            clauses.append('search MATCH ?'); args.append(fts_expression(understood['groups'], None if field == 'all' else field))
        extra, extra_args, author_filtered, filtered = filter_clauses(
            db, params, years, venue_any, exact_identifier=bool(understood.get('number') or understood.get('doi')))
        if not params.get('cursor'):
            fallback = ieee_doi_number_match(db, understood, extra, extra_args)
            if fallback:
                clauses, args = [fallback[0]], fallback[1]
        clauses += extra; args += extra_args
        ranked = use_fts and order == 'relevance'
        count_clauses, count_args = list(clauses), tuple(args)
        if understood.get('number') or understood.get('doi'):
            demoted = None
        fingerprint_fields = {k: str(v) for k, v in params.items() if k not in ('cursor', 'totals')}
        if demotion_token := _demotion_token(demoted, demotion_token):
            fingerprint_fields['demotion_token'] = demotion_token
        if include_tier:
            # A unified page may replay a keyset boundary with a different window size.
            fingerprint_fields.pop('limit', None)
        fingerprint = hashlib.sha256(json.dumps(fingerprint_fields, sort_keys=True).encode()).hexdigest()[:16]
        position, tier = None, 0
        if params.get('cursor') and totals != 'only':
            try:
                position = json.loads(base64.urlsafe_b64decode(str(params['cursor']) + '==='))
                if not isinstance(position, dict):
                    raise ValueError()
                tier = position.get('tier', 0)
                if include_tier and not demotion_token and 'tier' not in position:
                    legacy = {**fingerprint_fields, 'limit': str(params['limit'])} if 'limit' in params else fingerprint_fields
                    legacy_fingerprint = hashlib.sha256(json.dumps(legacy, sort_keys=True).encode()).hexdigest()[:16]
                else:
                    legacy_fingerprint = fingerprint
                if position['query'] not in (fingerprint, legacy_fingerprint) or tier not in (0, 1) or (tier and not demoted):
                    raise ValueError()
                page_boundary(ranked, position)
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                raise ValueError('Invalid page cursor') from None
        impossible = False
        if use_fts:
            for field_name, index_name in [('abstract_state', 'docs_abstract_year'), ('keywords_state', 'docs_keywords_year')]:
                if params.get(field_name) and not db.execute('SELECT 1 FROM docs INDEXED BY ' + index_name
                                                           + ' WHERE ' + field_name + '=? LIMIT 1',
                                                           (str(params[field_name]),)).fetchone():
                    impossible = True
        source = ('search' if ranked and not filtered else
                  'search CROSS JOIN docs d INDEXED BY docs_facets_by_id ON d.id=search.rowid') if use_fts else 'docs d'
        if not use_fts and not understood.get('number') and not understood.get('doi') and not author_filtered:
            preferred = ('docs_venue_cover' if params.get('venue') or venue_any else
                         'docs_abstract_year' if params.get('abstract_state') else
                         'docs_keywords_year' if params.get('keywords_state') else
                         'docs_group_year' if params.get('kind') else 'docs_year')
            source = 'docs d INDEXED BY ' + preferred
        score = 'search.rank' if ranked else '0.0'
        sort = 'search.rank,search.rowid' if ranked else 'd.year DESC,d.order_number DESC,d.number DESC'
        row_id = 'search.rowid' if use_fts else 'd.id'
        outer_sort = 'h.score,h.id' if ranked else 'd.year DESC,d.order_number DESC,d.number DESC'
        # Rank only identifiers first; fetching abstracts for every candidate makes common
        # searches proportional to the full text payload instead of the selected page.
        def fetch(boundary, limit, restriction=None):
            conditions, values = list(clauses), list(args)
            if boundary is not None:
                clause, keys = page_boundary(ranked, boundary)
                conditions.append(clause)
                values.extend(keys)
            if restriction is not None:
                clause, numbers = restriction
                conditions.append(clause)
                values.append(numbers)
            where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
            hits = ('SELECT ' + row_id + ' AS id,' + score + ' AS score FROM ' + source
                    + where + ' ORDER BY ' + sort + ' LIMIT ?')
            values.append(limit)
            if small_matches is not None and len(small_matches) == 1 and restriction is None:
                # A single match needs no corpus-wide BM25 score for ordering.
                hits, values = 'SELECT ? AS id,0.0 AS score', small_matches
            sql = ('WITH hits AS (' + hits + ') '
                   'SELECT d.number,d.doi,d.title,d.authors,d.publication,d.year,d.kind,d.venue,'
                   'd.abstract_state,d.keywords_state,d.updated,d.order_number,substr(d.abstract,1,400) AS snippet,'
                   'h.score AS rank,h.id AS index_id FROM hits h CROSS JOIN docs d ON d.id=h.id ORDER BY ' + outer_sort)
            return [dict(r) for r in db.execute(sql, values)]
        started = time.monotonic()
        db.set_progress_handler(lambda: int(time.monotonic() - started > 4), 10000)
        count_source = 'search' if use_fts and not filtered else source
        count_sql = ('SELECT COUNT(*) FROM ' + count_source
                     + (' WHERE ' + ' AND '.join(count_clauses) if count_clauses else ''))
        small_matches = None
        if ranked and not impossible and not params.get('cursor'):
            small_matches = small_match_set(db, understood['groups'], None if field == 'all' else field,
                                            extra, extra_args, count_args[0])
        total = None
        if totals != 'defer':
            if impossible:
                total = 0
            elif small_matches is not None:
                total = len(small_matches)
            else:
                total = db.execute(count_sql, count_args).fetchone()[0]
        rows = []
        if not impossible and total != 0 and small_matches != [] and totals != 'only':
            if demoted:
                words = tokens(query) if use_fts and field in ('all', 'title') else []
                rows = tiered_page(db, fetch, size, position, tier, demoted, use_fts, words, small_matches)
            else:
                rows = fetch(position, size + 1)
                if include_tier:
                    for row in rows:
                        row['_tier'] = 0
        cursor = None
        if len(rows) > size:
            rows = rows[:size]
            last = rows[-1]
            keys = {k: last[k] for k in ('rank', 'index_id', 'number', 'year', 'order_number')}
            if demoted:
                keys['tier'] = last['_tier']
            cursor = base64.urlsafe_b64encode(json.dumps({'query': fingerprint, **keys}).encode()).decode().rstrip('=')
        if demoted and not include_tier:
            for row in rows:
                row.pop('_tier')
        try:
            stale = time.time() - datetime.fromisoformat(meta['checked_at']).timestamp() > 120
        except (KeyError, TypeError, ValueError):
            stale = True
        return {'items': rows, 'total': total, 'next_cursor': cursor, 'index': meta, 'query': public_query(understood),
                'partial': meta.get('phase') != 'ready' or bool(meta.get('error')) or stale or
                           (author_filtered and meta.get('authors_phase') != 'ready')}


def tiered_page(db, fetch, size, position, tier, demoted, use_fts, words, small_matches):
    def is_demoted(row):
        return row['number'] in demoted and (not words or tokens(row['title']) != words)

    if small_matches is not None and len(small_matches) == 1:
        row, = fetch(None, 1)
        return [{**row, '_tier': int(is_demoted(row))}]
    target = size + 1
    rows, restriction = [], None
    if not tier:
        may_have_demoted = position is not None
        while len(rows) < target:
            batch = fetch(position, target)
            before = len(rows)
            for row in batch:
                if not is_demoted(row):
                    rows.append({**row, '_tier': 0})
                    if len(rows) == target:
                        return rows
            may_have_demoted |= len(rows) - before < len(batch)
            if len(batch) < target:
                if not may_have_demoted:
                    return rows
                break
            position = batch[-1]
            if len(rows) == before:
                restriction = demotion_filter(db, demoted, use_fts, words, title_column='search.title')
                clause, numbers = restriction
                rows.extend({**row, '_tier': 0} for row in fetch(position, target - len(rows), ('NOT (' + clause + ')', numbers)))
                break
        position = None
    if len(rows) < target:
        restriction = restriction or demotion_filter(db, demoted, use_fts, words, title_column='search.title')
        rows.extend({**row, '_tier': 1} for row in fetch(position, target - len(rows), restriction))
    return rows


def public_query(understood):
    value = {'terms': understood.get('terms', 'expand')}
    for key in ('number', 'doi', 'match_reason', 'fallback_number'):
        if understood.get(key):
            value[key] = understood[key]
    if understood.get('groups'):
        value['groups'] = describe(understood['groups'])
    return value


_RESULTS = OrderedDict()
_PENDING = {}
_RESULT_LOCK = threading.Lock()
_GENERATION_LOCK = threading.Lock()
_GENERATION_DB = None
_GENERATION_IDENTITY = None


def _generation():
    """Compare data_version on the same idle connection across requests."""
    global _GENERATION_DB, _GENERATION_IDENTITY
    path = (state_dir() / 'search.sqlite').absolute()
    with _GENERATION_LOCK:
        try:
            stamp = path.stat()
        except FileNotFoundError:
            identity = None
        else:
            identity = (path, stamp.st_dev, stamp.st_ino)
        if identity != _GENERATION_IDENTITY:
            if _GENERATION_DB is not None:
                _GENERATION_DB.close()
                _GENERATION_DB = _GENERATION_IDENTITY = None
            if identity is not None:
                _GENERATION_DB = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True,
                                                 timeout=5, check_same_thread=False)
                _GENERATION_DB.row_factory = sqlite3.Row
                _GENERATION_IDENTITY = identity
        if _GENERATION_DB is None:
            return None
        # Finish the statement before releasing the lock. No read snapshot lives
        # between requests, and a reopened connection starts a new cache epoch.
        version, = _GENERATION_DB.execute('PRAGMA data_version').fetchone()
        return _GENERATION_DB, version


def search(params, *, demoted=None, include_tier=False, demotion_token=''):
    """Share repeated reads; any committed index change invalidates cached results."""
    if params.get('totals', 'include') not in ('include', 'defer', 'only'):
        raise ValueError('Invalid totals mode')
    demotion_token = _demotion_token(demoted, demotion_token)
    options = (dict(demoted=demoted, include_tier=include_tier, demotion_token=demotion_token)
               if demotion_token or include_tier else {})
    if params.get('totals') == 'only':
        doi = normalize_doi(params.get('q')) if params.get('cursor') else None
        if doi and ieee_doi_fallback_target(doi):
            # This indexed count keeps the cursor to suppress the first-page DOI fallback.
            return _search_uncached({k: v for k, v in params.items() if k not in ('limit', 'sort')}, **options)
        # A count depends on the match set, not the page size, cursor or ordering.
        params = {k: v for k, v in params.items() if k not in ('limit', 'cursor', 'sort')}
    generation = _generation()
    if generation is None:
        return _search_uncached(params, **options)
    key = (*generation, json.dumps(params, sort_keys=True, default=str), demotion_token, include_tier)
    leader = False
    result = None
    with _RESULT_LOCK:
        entry = _RESULTS.get(key)
        if entry and entry[0] > time.monotonic():
            _RESULTS.move_to_end(key)
            result = entry[1]
        elif key in _PENDING:
            future = _PENDING[key]
        else:
            future = Future()
            _PENDING[key] = future
            leader = True
    cache_hit = not leader
    if result is None:
        if leader:
            try:
                result = _search_uncached(params, **options)
            except BaseException as error:
                with _RESULT_LOCK:
                    _PENDING.pop(key, None)
                future.set_exception(error)
                raise
            with _RESULT_LOCK:
                _RESULTS[key] = (time.monotonic() + 30, result)
                while len(_RESULTS) > 64:
                    _RESULTS.popitem(last=False)
                _PENDING.pop(key, None)
            future.set_result(result)
        else:
            result = future.result(timeout=6)
    # Never cache health/coverage timestamps, and do not let a caller mutate a shared page.
    current = None
    if cache_hit:
        with _GENERATION_LOCK:
            if _GENERATION_DB is generation[0]:
                try:
                    current = metadata(_GENERATION_DB)
                except Exception:
                    current = None
    elif result.get('index'):
        current = dict(result['index'])
    if current is None:
        with closing(connect('search.sqlite', read_only=True)) as db:
            current = metadata(db)
    try:
        stale = time.time() - datetime.fromisoformat(current['checked_at']).timestamp() > 120
    except (KeyError, TypeError, ValueError):
        stale = True
    return {**result, 'items': [dict(row) for row in result['items']], 'index': current,
            'partial': current.get('phase') != 'ready' or bool(current.get('error')) or stale or
                       (bool(params.get('field') == 'authors' or params.get('author_id')) and current.get('authors_phase') != 'ready'),
            'cache_hit': cache_hit}

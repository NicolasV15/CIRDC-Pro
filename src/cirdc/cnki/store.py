"""Short transactions and durable tasks in the independent CNKI MySQL database."""
import json
import os
import time
import uuid
from contextlib import contextmanager, nullcontext
from pathlib import Path

from .model import (PaperIdentityError, aliases, checksum, compatible_identity, connector_title_variant,
                    encode, merge_document, normalize, thesis_identity_key)
from .quality import classify_abstract_state
from .schema import connection, inspect


class Store:
    table = 'papers'
    is_local = False

    def __init__(self, config):
        self.config = config
        self.db = connection(config['mysql'])
        report = inspect(self.db, config['database_id'])
        if report['status'] != 'ready':
            self.db.close()
            raise ValueError('CNKI database contract rejected: ' + ','.join(report['issues']))
        with self.db.cursor() as cur:
            cur.execute('SET SESSION innodb_lock_wait_timeout=5')

    def close(self):
        self.db.close()

    def query(self, sql, params=()):
        with self.db.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def many(self, sql, params):
        if params:
            with self.db.cursor() as cur:
                cur.executemany(sql, params)

    @contextmanager
    def transaction(self):
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def state(self, name):
        rows = self.query('SELECT value FROM sync_state WHERE name=%s', (name,))
        return json.loads(rows[0]['value']) if rows else None

    def set_state(self, name, value):
        self.query('INSERT INTO sync_state(name,value) VALUES (%s,%s) '
                   'ON DUPLICATE KEY UPDATE value=VALUES(value)', (name, encode(value)))

    def create_job(self, kind, params, *, commit=True):
        job_id = uuid.uuid4().hex
        with self.transaction() if commit else nullcontext():
            self.query('INSERT INTO jobs(id,kind,status,params,checkpoint) VALUES (%s,%s,%s,%s,%s)',
                       (job_id, kind, 'pending', encode(params), '{}'))
        return job_id

    def job(self, job_id):
        rows = self.query('SELECT * FROM jobs WHERE id=%s', (job_id,))
        if not rows:
            raise ValueError('Unknown CNKI task')
        row = rows[0]
        for key in ('params', 'checkpoint'):
            row[key] = json.loads(row[key])
        return row

    def error(self, job_id, code, context, raw_ref=None):
        path = Path(self.config['state_dir']) / 'errors.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = encode({'job_id': job_id, 'code': code, 'context': context,
                        'raw_ref': raw_ref, 'recorded_at': time.time()}) + '\n'
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, entry.encode('utf-8'))
            os.fsync(fd)
        finally:
            os.close(fd)
        with self.transaction():
            self.query('INSERT INTO errors(job_id,code,context,raw_ref) VALUES (%s,%s,%s,%s)',
                       (job_id, code[:64], encode(context), raw_ref))
            self.query("UPDATE jobs SET status='failed',errors=errors+1 WHERE id=%s", (job_id,))

    def checkpoint(self, job_id, checkpoint, count=0):
        self.query('UPDATE jobs SET checkpoint=%s,records=records+%s WHERE id=%s',
                   (encode(checkpoint), count, job_id))

    def find_document(self, doc):
        candidates = {}
        for kind, value in aliases(doc):
            if kind == 'dedup_fingerprint':
                rows = self.query(f'SELECT * FROM {self.table} WHERE dedup_fingerprint=%s AND deleted=0', (value,))
                rows = [row for row in rows if compatible_identity(json.loads(row['document']), doc)]
            else:
                rows = self.query(f'SELECT p.* FROM {self.table} p JOIN paper_aliases a ON p.id=a.paper_id '
                                  'WHERE a.alias_kind=%s AND a.alias_value=%s AND p.deleted=0', (kind, value))
                if kind == 'cnki_id':
                    rows += self.query(f'SELECT * FROM {self.table} WHERE cnki_id=%s AND deleted=0', (value,))
            for row in rows:
                candidates[row['id']] = row
        if len(candidates) > 1:
            raise PaperIdentityError('ambiguous_paper_aliases', paper_ids=candidates)
        return next(iter(candidates.values()), None)

    def import_identity(self, doc):
        key = thesis_identity_key(doc)
        if not key or not doc.get('advisors'):
            return doc
        rows = self.query(f'SELECT id,document FROM {self.table} WHERE author=%s AND institution=%s '
                          'AND degree_year=%s AND degree=%s AND deleted=0', key)
        candidates = {row['id']: previous for row in rows
                      if connector_title_variant(previous := json.loads(row['document']), doc)}
        if not candidates:
            return doc
        known = self.find_document(doc)
        if not known:
            raise PaperIdentityError('possible_duplicate_paper', paper_ids=candidates)
        previous = candidates.get(known['id'])
        if previous and doc['cnki_id'].startswith('CNKI:') and known['cnki_id'] != doc['cnki_id']:
            # A manually redirected fallback identity should merge with its existing shard record on replay.
            return {**doc, **{key: previous[key] for key in ('cnki_id', 'title', 'dedup_fingerprint')}}
        return doc

    def _register_alias_pairs(self, paper_id, pairs):
        unique = list(dict.fromkeys(
            (kind, value) for kind, value in pairs if kind != 'dedup_fingerprint'
        ))
        if not unique:
            return
        clause = ' OR '.join(['(alias_kind=%s AND alias_value=%s)'] * len(unique))
        params = tuple(part for pair in unique for part in pair)
        rows = self.query('SELECT alias_kind,alias_value,paper_id FROM paper_aliases WHERE ' + clause, params)
        found = {(row['alias_kind'], row['alias_value']): row['paper_id'] for row in rows}
        missing = []
        for pair in unique:
            owner = found.get(pair)
            if owner is not None and owner != paper_id:
                raise PaperIdentityError('paper_alias_conflict', paper_ids=(owner, paper_id))
            if owner is None:
                missing.append((pair[0], pair[1], paper_id))
        if missing:
            self.many('INSERT INTO paper_aliases(alias_kind,alias_value,paper_id) VALUES (%s,%s,%s)', missing)

    def register_aliases(self, paper_id, doc):
        self._register_alias_pairs(paper_id, aliases(doc))

    def upsert(self, item, batch_id, existing=None):
        old = existing if existing is not None else self.find_document(item['document'])
        if old and not self.is_local:
            old = self.query('SELECT * FROM papers WHERE id=%s FOR UPDATE', (old['id'],))[0]
        doc = merge_document(old, item)
        previous = None
        if old:
            previous = json.loads(old['document'])
            old_state = previous.get('abstract_state') or classify_abstract_state(previous.get('abstract'))
            if old_state == 'complete' and doc.get('abstract_state') != 'complete':
                raise ValueError('abstract_quality_regression')
        doc_hash = checksum(doc)
        changed = not old or old['content_hash'] != doc_hash
        columns = ('cnki_id', 'db_code', 'filename', 'kns_filename', 'unit_code', 'issue_code',
                   'dedup_fingerprint', 'degree', 'title', 'title_en', 'author', 'advisors',
                   'institution', 'major', 'degree_year', 'clc_codes', 'keywords', 'abstract',
                   'abstract_en', 'abstract_state', 'keywords_state', 'doi', 'cnki_url')
        values = {key: doc.get(key) for key in columns}
        # Keep long routing keys in the document and SQLite mirror. MySQL's pinned column holds 32 characters.
        if not self.is_local and len(values['unit_code'] or '') > 32:
            values['unit_code'] = None
        for key in ('advisors', 'clc_codes'):
            values[key] = '; '.join(doc.get(key) or []) or None
        keywords = list(doc.get('keywords') or [])
        keywords += [k for k in doc.get('keywords_en') or [] if k not in keywords]
        values['keywords'] = '; '.join(keywords) or None
        values.update(document=encode(doc), source=item['source'], content_hash=doc_hash,
                      raw_hash=item['raw_hash'], raw_ref=item['raw_ref'], batch_id=batch_id,
                      normalizer_version=item['normalizer'], deleted=int(item.get('deleted', False)),
                      index_dirty=int(changed or bool(old and old['index_dirty'])),
                      shard_dirty=int(changed or bool(old and old['shard_dirty'])),
                      revision_count=(old['revision_count'] + int(changed)) if old else 0)
        if old:
            paper_id = old['id']
            self.query(f'UPDATE {self.table} SET ' + ','.join(key + '=%s' for key in values) + ' WHERE id=%s',
                       (*values.values(), paper_id))
        else:
            self.query(f'INSERT INTO {self.table}(' + ','.join(values) + ') VALUES (' +
                       ','.join(['%s'] * len(values)) + ')', tuple(values.values()))
            paper_id = self.query('SELECT last_insert_rowid() AS id' if self.is_local else
                                  'SELECT LAST_INSERT_ID() AS id')[0]['id']
        alias_sources = (previous, item['document'], doc) if old else (item['document'], doc)
        self._register_alias_pairs(
            paper_id,
            (pair for source in alias_sources for pair in aliases(source)),
        )
        exists = self.query('SELECT paper_id FROM observations WHERE paper_id=%s AND source=%s AND raw_hash=%s',
                            (paper_id, item['source'], item['raw_hash']))
        if not exists:
            self.query('INSERT INTO observations(paper_id,source,raw_hash,raw_ref,batch_id,accepted) '
                       'VALUES (%s,%s,%s,%s,%s,1)',
                       (paper_id, item['source'], item['raw_hash'], item['raw_ref'], batch_id))
        if self.is_local:
            from .index import _upsert_index_row
            _upsert_index_row(self.db, paper_id, doc, doc_hash, item.get('deleted', False))
            self.query('UPDATE documents SET index_dirty=0 WHERE id=%s', (paper_id,))
        return {'accepted': True, 'changed': changed, 'paper_id': paper_id, 'document': doc}

    def paper(self, cnki_id=None, *, paper_id=None, filename=None):
        if paper_id is not None:
            rows = self.query(f'SELECT * FROM {self.table} WHERE id=%s', (paper_id,))
        elif cnki_id:
            rows = self.query(f'SELECT * FROM {self.table} WHERE cnki_id=%s AND deleted=0', (cnki_id,))
            if not rows:
                rows = self.query(f'SELECT p.* FROM {self.table} p JOIN paper_aliases a ON p.id=a.paper_id '
                                  'WHERE a.alias_value=%s AND p.deleted=0', (cnki_id,))
        elif filename:
            rows = self.query(f'SELECT p.* FROM {self.table} p JOIN paper_aliases a ON p.id=a.paper_id '
                              "WHERE a.alias_kind IN ('kns_filename','doi_slug') AND a.alias_value=%s AND p.deleted=0",
                              (filename.lower(),))
        else:
            return None
        ids = {row['id'] for row in rows}
        if len(ids) > 1:
            raise PaperIdentityError('ambiguous_paper_aliases', paper_ids=ids)
        if not rows:
            return None
        row = rows[0]
        row['document'] = json.loads(row['document'])
        return row

    def record_manifest(self, path, snapshot, digest):
        cov = snapshot['coverage']
        self.query('DELETE FROM manifests WHERE path=%s', (path,))
        self.query('INSERT INTO manifests(path,shard_id,sha256,digest,record_count,coverage_status,expected_total) '
                   'VALUES (%s,%s,%s,%s,%s,%s,%s)',
                   (path, snapshot['shard']['shard_id'], digest, digest,
                    len(snapshot['records']), cov['status'], cov['expected_total']))


class LocalStore(Store):
    """SQLite preview uses the same merge, alias and manifest operations."""
    table = 'documents'
    is_local = True

    def __init__(self, config):
        import sqlite3

        from .index import bind_index, open_index
        if not config.get('database_id'):
            raise ValueError('database_id_required')
        self.config = config
        self.db = open_index(config['index_path'], database_id=config['database_id'])
        try:
            bind_index(self.db, config['database_id'])
            self.db.row_factory = sqlite3.Row
            legacy = self.query("SELECT document FROM documents WHERE dedup_fingerprint=''")
            with self.transaction():
                for row in legacy:
                    doc = json.loads(row['document'])
                    item = normalize(doc, source=doc.get('metadata_source') or 'legacy',
                                     raw_ref=doc.get('raw_ref') or 'legacy',
                                     raw_hash=doc.get('raw_hash') or checksum(doc), trust_abstract_state=True)
                    self.upsert(item, 'legacy-index-upgrade')
        except BaseException:
            self.db.close()
            raise

    def query(self, sql, params=()):
        cur = self.db.execute(sql.replace('%s', '?'), params)
        return [dict(row) for row in cur.fetchall()] if cur.description else []

    def many(self, sql, params):
        if params:
            self.db.executemany(sql.replace('%s', '?'), params)

"""Durable resource requests; this is a receipt store, never a worker queue."""
import fcntl
import json
import logging
import sqlite3
import threading
import time
import uuid
from contextlib import closing

from .agent_runtime import BusyError
from .settings import connect, state_dir

_INITIALIZED_DBS = set()
_INITIALIZED_LOCK = threading.Lock()


def _is_missing_table(exc):
    return 'no such table' in str(exc).lower()


class RequestStore:
    def _ensure_schema(self):
        path = state_dir() / 'agent-requests.sqlite'
        key = str(path)
        if path.is_file() and key in _INITIALIZED_DBS:
            return
        with _INITIALIZED_LOCK:
            if path.is_file() and key in _INITIALIZED_DBS:
                return
            with closing(connect('agent-requests.sqlite')) as db:
                db.execute('CREATE TABLE IF NOT EXISTS requests ('
                           'id TEXT PRIMARY KEY, number TEXT NOT NULL, resources TEXT NOT NULL, '
                           'references_json TEXT NOT NULL, history TEXT NOT NULL, created REAL NOT NULL, '
                           'updated REAL NOT NULL, UNIQUE(number, resources))')
                db.commit()
            _INITIALIZED_DBS.add(key)

    def db(self, *, read_only=False):
        if read_only:
            path = state_dir() / 'agent-requests.sqlite'
            if not path.is_file():
                return None
            return connect('agent-requests.sqlite', read_only=True)
        self._ensure_schema()
        return connect('agent-requests.sqlite')

    def ensure(self, number, resources, submit):
        """Serialize submissions across processes, preserving every changed reference.

        Provider submission must itself reuse active jobs and retain failed jobs.
        If this transaction is interrupted after submission, the next submission
        reattaches to those jobs; it must not implicitly retry them.
        """
        key = json.dumps(sorted(resources))
        directory = state_dir() / 'agent-submit-locks'
        directory.mkdir(mode=0o700, exist_ok=True)
        with (directory / (number + '.lock')).open('a') as lock:
            start = time.monotonic()
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
            except BlockingIOError:
                raise BusyError() from None
            logging.getLogger('siftra.agent').info('agent_submit_lock seconds=%.3f', time.monotonic()-start)
            with closing(self.db()) as db:
                row = db.execute('SELECT * FROM requests WHERE number=? AND resources=?', (number, key)).fetchone()
            reference = json.loads(row['references_json']) if row else {}
            history = json.loads(row['history']) if row else []
            request_id = row['id'] if row else uuid.uuid4().hex
            values, new_reference = submit(reference)
            if reference and reference != new_reference:
                history.append({'at': row['updated'], 'references': reference})
            now = time.time()
            with closing(self.db()) as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('INSERT INTO requests VALUES(?,?,?,?,?,?,?) '
                           'ON CONFLICT(id) DO UPDATE SET references_json=excluded.references_json, '
                           'history=excluded.history, updated=excluded.updated',
                           (request_id, number, key, json.dumps(new_reference), json.dumps(history),
                            row['created'] if row else now, now))
                db.commit()
            logging.getLogger('siftra.agent').info('agent_receipt_saved request_id=%s seconds=%.3f', request_id, time.time()-now)
        from ..compat import env_get
        from .task_origins import CURRENT, response_jobs
        from .visits import visit_store
        context = CURRENT.get()
        try:
            from .auth import audit_record
            audit_record('resource-api', 'resource_api_receipt', request_id, json.dumps({
                'id': (context or {}).get('id'), 'request_id': request_id, 'number': number}))
        except Exception:
            logging.getLogger('siftra.agent').warning('resource_receipt_audit_unavailable')
        path = env_get('SIFTRA_WEB_VISITS_FILE', 'CIRDC_WEB_VISITS_FILE')
        if context and path:
            try:
                links = response_jobs({'number': number, 'resources': values}, number)
                if links:
                    visit_store(path).record_task({**context, 'status': context.get('response_status', 202), 'outcome': 'associated'}, links)
            except Exception:
                logging.getLogger('siftra.agent').exception('agent_task_origin_failed')
        return request_id, values

    def find(self, number, resources):
        db = self.db(read_only=True)
        if db is None:
            return None
        try:
            with closing(db):
                row = db.execute('SELECT id FROM requests WHERE number=? AND resources=?',
                                 (number, json.dumps(sorted(resources)))).fetchone()
            return row['id'] if row else None
        except sqlite3.OperationalError as exc:
            if _is_missing_table(exc):
                return None
            raise

    def find_resource(self, number, resource):
        db = self.db(read_only=True)
        if db is None:
            return None
        try:
            with closing(db):
                rows = db.execute('SELECT id,resources FROM requests WHERE number=? ORDER BY updated DESC', (number,)).fetchall()
            return next((row['id'] for row in rows if resource in json.loads(row['resources'])), None)
        except sqlite3.OperationalError as exc:
            if _is_missing_table(exc):
                return None
            raise

    def get(self, request_id):
        db = self.db(read_only=True)
        if db is None:
            return None
        try:
            with closing(db):
                row = db.execute('SELECT * FROM requests WHERE id=?', (request_id,)).fetchone()
        except sqlite3.OperationalError as exc:
            if _is_missing_table(exc):
                return None
            raise
        if not row:
            return None
        return {'id': row['id'], 'number': row['number'], 'resources': json.loads(row['resources']),
                'references': json.loads(row['references_json']), 'attempt_history': json.loads(row['history']),
                'created_at': row['created'], 'updated_at': row['updated']}

    def recent(self, limit=100):
        db = self.db(read_only=True)
        if db is None:
            return []
        try:
            with closing(db):
                receipts = [dict(row) for row in db.execute(
                    'SELECT id,number,resources,references_json,history,created,updated FROM requests ORDER BY updated DESC LIMIT ?',
                    (limit,))]
        except sqlite3.OperationalError as exc:
            if _is_missing_table(exc):
                return []
            raise
        for receipt in receipts:
            for key in ('resources', 'references_json', 'history'):
                receipt[key] = json.loads(receipt[key])
        return receipts

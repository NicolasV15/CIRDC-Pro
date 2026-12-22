import hashlib
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError
from .settings import connect, state_dir


READER_SESSION_SECONDS = 30 * 86400
ADMIN_SESSION_SECONDS = 3600
SESSION_RENEW_INTERVAL = 86400


def audit_record(actor, action, target, detail=''):
    """Append an audit row without instantiating Accounts (avoids Argon2id + migrations)."""
    db = connect('accounts.sqlite')
    try:
        with db:
            db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES(?,?,?,?,?)',
                       (time.time(), actor, action, target, detail))
        return
    except sqlite3.OperationalError:
        pass
    finally:
        db.close()
    Accounts().audit(actor, action, target, detail)


def audit_list(actor, limit=100):
    """Read recent audit rows for an actor without running Argon2id or write migrations."""
    path = state_dir() / 'accounts.sqlite'
    if not path.is_file():
        return []
    db = connect('accounts.sqlite', read_only=True)
    try:
        return [dict(row) for row in db.execute(
            'SELECT id,at,action,target,detail FROM audit WHERE actor=? ORDER BY id DESC LIMIT ?',
            (actor, limit))]
    except sqlite3.OperationalError:
        return []
    finally:
        db.close()


def session_lifetime(interface):
    return ADMIN_SESSION_SECONDS if interface == 'admin' else READER_SESSION_SECONDS


class Accounts:
    def __init__(self):
        self.hasher = PasswordHasher()
        self.dummy = self.hasher.hash(secrets.token_urlsafe(32))
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS users(
              username TEXT PRIMARY KEY,password_hash TEXT NOT NULL,role TEXT NOT NULL,
              active INTEGER NOT NULL DEFAULT 1,must_change INTEGER NOT NULL DEFAULT 1,
              created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(
              token_hash TEXT PRIMARY KEY,username TEXT NOT NULL,interface TEXT NOT NULL,
              csrf TEXT NOT NULL,expires REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS session_user ON sessions(username);
            CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY,username TEXT,ip TEXT,at REAL);
            CREATE INDEX IF NOT EXISTS attempt_time ON attempts(at);
            CREATE TABLE IF NOT EXISTS audit(
              id INTEGER PRIMARY KEY,at REAL NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,
              target TEXT NOT NULL,detail TEXT NOT NULL);
            ''')
        self.migrate()

    def migrate(self):
        """Additive, repeatable schema changes; one transaction, so a failure leaves no partial change."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(users)')}
            if 'origin' not in columns:
                db.execute("ALTER TABLE users ADD COLUMN origin TEXT NOT NULL DEFAULT 'admin'")
            db.execute('''CREATE TABLE IF NOT EXISTS signups(id INTEGER PRIMARY KEY,ip TEXT NOT NULL,at REAL NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS user_settings(
              username TEXT PRIMARY KEY,theme TEXT,theme_pair TEXT,language TEXT,font TEXT,image_backdrop TEXT,updated REAL NOT NULL)''')
            setting_columns = {row['name'] for row in db.execute('PRAGMA table_info(user_settings)')}
            if 'font' not in setting_columns:
                db.execute('ALTER TABLE user_settings ADD COLUMN font TEXT')
            if 'theme_pair' not in setting_columns:
                db.execute('ALTER TABLE user_settings ADD COLUMN theme_pair TEXT')
            if 'image_backdrop' not in setting_columns:
                db.execute('ALTER TABLE user_settings ADD COLUMN image_backdrop TEXT')
            db.execute('''CREATE TABLE IF NOT EXISTS favorites(
              id INTEGER PRIMARY KEY,username TEXT NOT NULL,source TEXT NOT NULL,paper_id TEXT NOT NULL,
              version INTEGER NOT NULL DEFAULT 0,identifier TEXT NOT NULL,title TEXT NOT NULL,year INTEGER,
              created REAL NOT NULL,UNIQUE(username,source,paper_id,version))''')
            db.execute('CREATE INDEX IF NOT EXISTS favorite_user ON favorites(username,id)')
            db.execute('''CREATE TABLE IF NOT EXISTS archives(
              id TEXT PRIMARY KEY,username TEXT NOT NULL,path TEXT NOT NULL,filename TEXT NOT NULL,
              created REAL NOT NULL,expires REAL NOT NULL)''')

    @contextmanager
    def db(self):
        db = connect('accounts.sqlite')
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def ro_db(self):
        db = connect('accounts.sqlite', read_only=True)
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def valid_username(username):
        return isinstance(username, str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', username)

    def register(self, username, password, ip, limit=5, window=3600):
        """Self-service sign-up: always an ordinary reader who keeps the chosen password."""
        if not self.valid_username(username) or not isinstance(password, str) or not 8 <= len(password) <= 1024:
            raise ValueError('Invalid account or password (minimum 8 characters)')
        with self.db() as db:
            db.execute('DELETE FROM signups WHERE at<?', (time.time() - window,))
            if db.execute('SELECT COUNT(*) FROM signups WHERE ip=?', (ip,)).fetchone()[0] >= limit:
                raise PermissionError('Too many registrations; try again later')
            db.execute('INSERT INTO signups(ip,at) VALUES(?,?)', (ip, time.time()))
        value = self.hasher.hash(password)
        with self.db() as db:
            inserted = db.execute('INSERT OR IGNORE INTO users(username,password_hash,role,must_change,created,origin) '
                                  "VALUES(?,?,'reader',0,?,'self')", (username, value, time.time())).rowcount
            if not inserted:
                raise FileExistsError('Account already exists')
            self.audit(username, 'account_register', username, '', db)

    def create(self, username, password, role='reader', actor='bootstrap'):
        if not self.valid_username(username) or len(password) < 8 or len(password) > 1024 or role not in ('reader', 'admin'):
            raise ValueError('Invalid account or password (minimum 8 characters)')
        value = self.hasher.hash(password)
        with self.db() as db:
            inserted = db.execute('INSERT OR IGNORE INTO users(username,password_hash,role,created) VALUES(?,?,?,?)',
                                  (username, value, role, time.time())).rowcount
            if not inserted:
                if actor != 'bootstrap':
                    raise ValueError('Account already exists')
                return False
            self.audit(actor, 'account_create', username, '', db)
            return True

    def audit(self, actor, action, target='', detail='', db=None):
        if db is None:
            with self.db() as connection:
                self.audit(actor, action, target, detail, connection)
            return
        db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES(?,?,?,?,?)',
                   (time.time(), actor, action, str(target), str(detail)[:1000]))

    @staticmethod
    def _recheck_user(db, user):
        """Revalidate the snapshot used by Argon2 while holding the write lock."""
        if not user or not user['active']:
            return None
        return db.execute(
            'SELECT role,must_change FROM users WHERE username=? AND password_hash=? '
            'AND active=1 AND role=?',
            (user['username'], user['password_hash'], user['role'])).fetchone()

    def login(self, username, password, interface, ip):
        if not isinstance(username, str) or not isinstance(password, str) or len(password) > 1024:
            raise ValueError('Invalid credentials')
        with self.db() as db:
            db.execute('DELETE FROM attempts WHERE at<?', (time.time() - 900,))
            failures = db.execute('SELECT COUNT(*) FROM attempts WHERE username=? OR ip=?', (username, ip)).fetchone()[0]
            if failures >= 5:
                raise PermissionError('Too many attempts; try again in 15 minutes')
            user = db.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
        try:
            correct = self.hasher.verify(user['password_hash'] if user else self.dummy, password)
        except (VerificationError, InvalidHashError):
            correct = False
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current = self._recheck_user(db, user) if correct else None
            if current and (interface == 'reader' or (interface == 'admin' and current['role'] == 'admin')):
                token = secrets.token_urlsafe(32)
                csrf = secrets.token_urlsafe(32)
                db.execute('DELETE FROM sessions WHERE expires<?', (time.time(),))
                db.execute('DELETE FROM attempts WHERE username=?', (username,))
                db.execute('INSERT INTO sessions VALUES(?,?,?,?,?)',
                           (hashlib.sha256(token.encode()).hexdigest(), username, interface, csrf,
                            time.time() + session_lifetime(interface)))
                self.audit(username, 'login', interface, '', db)
                return token, {'username': username, 'role': current['role'],
                               'must_change': bool(current['must_change']), 'csrf': csrf}
            db.execute('INSERT INTO attempts(username,ip,at) VALUES(?,?,?)', (username, ip, time.time()))
            self.audit(username, 'login_failed', '', '', db)
        # Commit the failure and its rate-limit entry before reporting rejection.
        raise ValueError('Username or password is incorrect')

    def session(self, token, interface):
        if not token:
            return None
        with self.ro_db() as db:
            row = db.execute('SELECT u.username,u.role,u.must_change,s.csrf FROM sessions s '
                             'JOIN users u ON u.username=s.username WHERE token_hash=? '
                             'AND s.interface=? AND s.expires>? AND u.active=1',
                             (hashlib.sha256(token.encode()).hexdigest(), interface, time.time())).fetchone()
            if not row:
                return None
            result = dict(row)
            result['must_change'] = bool(result['must_change'])
            return result

    def logout(self, token):
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE token_hash=?', (hashlib.sha256(token.encode()).hexdigest(),))

    def renew(self, token, interface):
        """Renew a returning reader at most daily, without reviving expired or revoked sessions."""
        if not token or interface != 'reader':
            return False
        now = time.time()
        with self.db() as db:
            return bool(db.execute(
                'UPDATE sessions SET expires=? WHERE token_hash=? AND interface=? '
                'AND expires>? AND expires<=? '
                'AND username IN (SELECT username FROM users WHERE active=1 AND must_change=0)',
                (now + READER_SESSION_SECONDS, hashlib.sha256(token.encode()).hexdigest(), interface,
                 now, now + READER_SESSION_SECONDS - SESSION_RENEW_INTERVAL)).rowcount)

    def change(self, username, current_password, new_password):
        if not isinstance(new_password, str) or len(new_password) < 8 or len(new_password) > 1024:
            raise ValueError('New password must have 8 to 1024 characters')
        with self.db() as db:
            row = db.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
        if not row or not row['active']:
            raise ValueError('Current password is incorrect')
        try:
            self.hasher.verify(row['password_hash'], current_password)
        except VerificationError:
            raise ValueError('Current password is incorrect') from None
        try:
            same = self.hasher.verify(row['password_hash'], new_password)
        except VerificationError:
            same = False
        if same:
            raise ValueError('Choose a different password')
        value = self.hasher.hash(new_password)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self._recheck_user(db, row):
                raise ValueError('Current password is incorrect')
            self._write_password(db, username, value, must_change=False, actor=username)

    def _write_password(self, db, username, value, must_change, actor):
        updated = db.execute('UPDATE users SET password_hash=?,must_change=? WHERE username=?',
                             (value, int(must_change), username))
        if not updated.rowcount:
            raise ValueError('Unknown account')
        db.execute('DELETE FROM sessions WHERE username=?', (username,))
        self.audit(actor, 'password_reset', username, '', db)

    def reset(self, username, password, must_change=True, actor='local-cli'):
        if not isinstance(password, str) or not 8 <= len(password) <= 1024:
            raise ValueError('Password must have 8 to 1024 characters')
        value = self.hasher.hash(password)
        with self.db() as db:
            self._write_password(db, username, value, must_change, actor)

    def disable(self, username, active, actor):
        if username == actor and not active:
            raise ValueError('The current administrator cannot disable their own account')
        with self.db() as db:
            if not db.execute('SELECT 1 FROM users WHERE username=?', (username,)).fetchone():
                raise ValueError('Unknown account')
            db.execute('UPDATE users SET active=? WHERE username=?', (int(active), username))
            db.execute('DELETE FROM sessions WHERE username=?', (username,))
            self.audit(actor, 'account_enable' if active else 'account_disable', username, '', db)

    def list(self):
        with self.ro_db() as db:
            return [dict(r) for r in db.execute('SELECT username,role,active,must_change,created,origin FROM users ORDER BY username')]

    def events(self):
        with self.ro_db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 100')]

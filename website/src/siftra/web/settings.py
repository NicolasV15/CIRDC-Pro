import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from ..compat import compat_path, env_get


def state_dir():
    configured = env_get('SIFTRA_WEB_STATE', 'CIRDC_WEB_STATE')
    if configured:
        path = Path(configured).expanduser()
    else:
        path = compat_path(Path.home() / '.local/state/siftra-web', Path.home() / '.local/state/cirdc-web')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


RETRY_DELAYS = (0.25, 1.0, 2.0)
WRITER_BUSY_TIMEOUT = 30000


def cleanup(resource, method):
    """Best-effort cleanup while propagating an existing failure."""
    if resource is not None:
        try:
            getattr(resource, method)()
        except BaseException:
            return False
    return True


@contextmanager
def managed(resource):
    try:
        yield resource
    except BaseException:
        cleanup(resource, 'close')
        raise
    else:
        resource.close()


def database_error(error):
    import pymysql
    return isinstance(error, (sqlite3.Error, pymysql.MySQLError))


def sqlite_busy(error):
    code = getattr(error, 'sqlite_errorcode', None)
    return (isinstance(error, sqlite3.Error) and type(code) is int
            and code & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED))


def transient_database_error(error):
    if isinstance(error, sqlite3.Error):
        return sqlite_busy(error)
    import pymysql
    if isinstance(error, (pymysql.OperationalError, pymysql.InterfaceError)):
        code = error.args[0] if error.args else None
        return type(code) is int and (code in (1040, 1053, 1205, 1213, 2002, 2003, 2006, 2013, 2055)
                                     or code == 0 and isinstance(error, pymysql.InterfaceError))
    return False


def retry_database(phase, action, rollback=None, *, retry_if=transient_database_error):
    """Replay only the caller's explicit, idempotent transaction boundary."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            return action()
        except BaseException as error:
            if not getattr(error, 'indexer_phase', None):
                error.indexer_phase = phase
            rolled_back = True
            if rollback is not None:
                try:
                    rollback()
                except BaseException:
                    rolled_back = False
                    error.indexer_rollback_failed = True
            if (not rolled_back or not isinstance(error, Exception)
                    or not retry_if(error) or attempt == len(RETRY_DELAYS)):
                raise
            time.sleep(RETRY_DELAYS[attempt])


def mysql_transaction(config, phase, action, snapshot=False):
    """A fresh source connection per replay; never reconnect arbitrary SQL."""
    from ..store import Store

    def attempt():
        with managed(Store(config)) as store:
            try:
                if snapshot:
                    store.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                    store.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
                value = action(store)
                store.db.commit()
                return value
            except BaseException:
                cleanup(store.db, 'rollback')
                raise

    return retry_database(phase, attempt, retry_if=lambda error: (
        not isinstance(error, sqlite3.Error) and transient_database_error(error)))


def sqlite_transaction(db, phase, action):
    def attempt():
        db.execute('BEGIN IMMEDIATE')
        value = action()
        db.commit()
        return value
    return retry_database(phase, attempt, rollback=db.rollback)


def connect(name, busy_timeout=5000, *, read_only=False):
    path = state_dir() / name
    busy_timeout = max(0, int(busy_timeout))
    target = path.absolute().as_uri() + '?mode=ro' if read_only else path
    db = sqlite3.connect(target, uri=read_only, timeout=busy_timeout / 1000)
    try:
        if not read_only:
            path.chmod(0o600)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout=' + str(busy_timeout))
        if not read_only:
            if name == 'search.sqlite':
                if db.execute('PRAGMA journal_mode=WAL').fetchone()[0] != 'wal':
                    raise RuntimeError('Search index requires SQLite WAL mode')
                db.execute('PRAGMA synchronous=NORMAL')
                db.execute('PRAGMA wal_autocheckpoint=1000')
                db.execute('PRAGMA journal_size_limit=67108864')
            else:
                db.execute('PRAGMA journal_mode=DELETE')
        if name == 'search.sqlite':
            db.execute('PRAGMA cache_size=-131072')
            db.execute('PRAGMA temp_store=MEMORY')
            if read_only:
                started = time.monotonic()
                db.set_progress_handler(lambda: int(time.monotonic() - started > 6), 10000)
    except BaseException:
        cleanup(db, 'close')
        raise
    return db

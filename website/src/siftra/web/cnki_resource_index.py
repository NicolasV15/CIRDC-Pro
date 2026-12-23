"""Read-only SQLite projection for CNKI bundle availability.

Only explicit bundle builds and sync commands open a writer. Reader GET paths
use read-only snapshot URIs and lightweight directory stat checks without
creating databases or SQLite WAL/SHM sidecars.
"""
from __future__ import annotations

import argparse
import errno
import fcntl
import hashlib
import json
import os
import sqlite3
import stat
import threading
from collections import OrderedDict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .cnki_resources import ARCHIVE_PATH, LocalBundleProvider, ResourceError, _safe_key

DB_CODES = ("CDFD", "CMFD", "CDMD", "CNKI")
PROJECTION_FILENAME = "cnki-resources.sqlite"
SCHEMA_VERSION = "1"
SYNC_BATCH_SIZE = 500
_STALE_CLOCK_GRACE_NS = 2_000_000_000
_STATUS_CACHE: OrderedDict[tuple, dict] = OrderedDict()
_STATUS_CACHE_LOCK = threading.Lock()


def _stat_token(path: Path) -> tuple[int, int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_ino, info.st_mtime_ns, info.st_size)


def _meta_int(meta: dict[str, str], key: str) -> int | None:
    raw = meta.get(key)
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_ns(value: str | None) -> int | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1_000_000_000)


def resource_index_path(config_or_raw_root=None, *, projection_path=None) -> Path | None:
    """Resolve the projection SQLite path.

    Priority: explicit projection_path > config['resource_index_path'] >
    Path(raw_root) / 'cnki-resources.sqlite'.
    """
    if projection_path:
        return Path(projection_path).expanduser().resolve()
    if isinstance(config_or_raw_root, dict):
        if config_or_raw_root.get("resource_index_path"):
            return Path(config_or_raw_root["resource_index_path"]).expanduser().resolve()
        if config_or_raw_root.get("raw_root"):
            return Path(config_or_raw_root["raw_root"]).expanduser().resolve() / PROJECTION_FILENAME
        return None
    if config_or_raw_root:
        return Path(config_or_raw_root).expanduser().resolve() / PROJECTION_FILENAME
    return None


@contextmanager
def snapshot_uri(path: Path):
    """Serve a checkpointed projection without creating SQLite WAL sidecars.

    Matches cnki_fulltext._snapshot_uri: pin the checkpoint with the writer's
    shared lock while using immutable mode. If a live WAL exists or a writer
    holds the exclusive lock, let SQLite read the committed WAL normally.
    """
    path = Path(path)
    uri = path.as_uri() + "?mode=ro"
    try:
        lock = path.with_suffix(".lock").open("rb")
    except FileNotFoundError:
        yield uri
        return
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            yield uri
            return
        wal = Path(str(path) + "-wal")
        if not wal.exists() or wal.stat().st_size == 0:
            uri += "&immutable=1"
        yield uri


_snapshot_uri = snapshot_uri


@contextmanager
def _reader(uri: str):
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def initialize(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS resource_availability(
            cnki_id TEXT PRIMARY KEY,
            paper_id INTEGER,
            db_code TEXT NOT NULL,
            item_key TEXT NOT NULL,
            state TEXT NOT NULL,
            reading_ready INTEGER NOT NULL DEFAULT 0,
            pdf_state TEXT NOT NULL,
            caj_state TEXT NOT NULL,
            document_state TEXT NOT NULL,
            document_version TEXT,
            source_format TEXT,
            toc_count INTEGER NOT NULL DEFAULT 0,
            error_code TEXT,
            bundle_mtime_ns INTEGER,
            manifest_sha256 TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_cnki_res_state_cnki_id
            ON resource_availability(state, cnki_id);
        CREATE INDEX IF NOT EXISTS idx_cnki_res_paper_id
            ON resource_availability(paper_id);
    """)


@contextmanager
def _writer(path: Path):
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with closing(sqlite3.connect(path)) as db:
            db.row_factory = sqlite3.Row
            # Reject a misconfigured path before changing another catalog's journal or schema.
            has_tables = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone()
            if has_tables:
                cols = {r[1] for r in db.execute("PRAGMA table_info(resource_availability)")}
                if "cnki_id" not in cols or "pdf_state" not in cols:
                    raise ValueError("not_cnki_resource_projection")
            db.execute("PRAGMA journal_mode=WAL")
            initialize(db)
            yield db
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _dir_stat_snapshot(root: Path | None) -> dict[str, list[int]]:
    """Lightweight O(1) stat snapshot of raw_root/papers and db_code dirs."""
    if root is None:
        return {}
    papers = root / "papers"
    try:
        info = papers.lstat()
    except FileNotFoundError:
        return {}
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ResourceError("unsafe_bundle_directory")
    snap = {"": [info.st_mtime_ns, info.st_nlink]}
    for db_code in DB_CODES:
        sub = papers / db_code
        try:
            sub_info = sub.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(sub_info.st_mode) or not stat.S_ISDIR(sub_info.st_mode):
            raise ResourceError("unsafe_bundle_directory")
        snap[db_code] = [sub_info.st_mtime_ns, sub_info.st_nlink]
    return snap


def _has_any_bundle_dir(root: Path | None) -> bool:
    """Return True as soon as any non-temp bundle entry is spotted under papers/."""
    if root is None:
        return False
    papers = root / "papers"
    try:
        info = papers.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ResourceError("unsafe_bundle_directory")
    for db_code in DB_CODES:
        sub = papers / db_code
        try:
            sub_info = sub.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(sub_info.st_mode) or not stat.S_ISDIR(sub_info.st_mode):
            raise ResourceError("unsafe_bundle_directory")
        with os.scandir(sub) as entries:
            for entry in entries:
                if entry.name.endswith(".lock") or entry.name.startswith(".cnki-build-"):
                    continue
                return True
    return False


def _publication_matches(before, after, db_code, added):
    """Only the published namespace and, when created, its parent may change."""
    if db_code not in after or any(before.get(code) != after.get(code) for code in DB_CODES if code != db_code):
        return False
    if db_code in before:
        if before[""] != after[""]:
            return False
    elif "" in before and after[""][1] != 1 and after[""][1] != before[""][1] + 1:
        return False
    # Staging and lock files affect mtime, but leave no extra subdirectory.
    # A link count of 1 means this filesystem does not report directory counts.
    old_links = before[db_code][1] if db_code in before else 2
    return after[db_code][1] in (1, old_links + int(added))


def _save_meta(db: sqlite3.Connection, root: Path | None, *, synced: bool, stamp: str | None = None,
               publication=None) -> dict:
    stamp = stamp or _now_iso()
    row = db.execute("""
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN state='ready' THEN 1 ELSE 0 END) AS ready,
               SUM(CASE WHEN state='missing' THEN 1 ELSE 0 END) AS missing,
               SUM(CASE WHEN state='corrupt' THEN 1 ELSE 0 END) AS corrupt
        FROM resource_availability
    """).fetchone()
    total = int(row["total"] or 0)
    ready = int(row["ready"] or 0)
    missing = int(row["missing"] or 0)
    corrupt = int(row["corrupt"] or 0)
    dir_snap = _dir_stat_snapshot(root)
    meta = {} if synced else dict(db.execute("SELECT key, value FROM meta"))
    effective_synced = stamp if synced else (meta.get("synced_at") or "").strip() or None
    # A standalone upsert/removal cannot vouch for earlier filesystem changes.
    # Only a clean pre-publication snapshot may advance a full-sync baseline.
    baseline_current = synced
    if not synced and effective_synced and meta.get("phase") != "partial":
        before, db_code, added = publication or (dir_snap, None, False)
        baseline_current = meta.get("dir_mtimes") == json.dumps(before, sort_keys=True)
        if baseline_current and publication:
            baseline_current = _publication_matches(before, dir_snap, db_code, added)
    values = {
        "schema_version": SCHEMA_VERSION,
        "phase": "ready" if baseline_current else "partial",
        "updated_at": stamp,
        "total_bundles": str(total),
        "ready_bundles": str(ready),
        "corrupt_bundles": str(corrupt),
    }
    if baseline_current or not effective_synced:
        values["dir_mtimes"] = json.dumps(dir_snap, sort_keys=True)
    if synced:
        values["synced_at"] = stamp
    db.executemany("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", values.items())
    return {
        "total": total,
        "ready": ready,
        "missing": missing,
        "corrupt": corrupt,
        "updated_at": stamp,
        "synced_at": effective_synced,
    }


def _coerce_paper_id(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 1:
        return value
    if isinstance(value, str) and value.isdigit() and int(value) >= 1:
        return int(value)
    return None


def _error_code_from_exc(exc: Exception) -> str:
    if isinstance(exc, ResourceError):
        return exc.code
    if isinstance(exc, OSError) and exc.errno == errno.ELOOP:
        return "unsafe_resource_symlink"
    return "corrupt_bundle"


def _corrupt_record(
    cnki_id: str,
    db_code: str,
    item_key: str,
    error_code: str,
    *,
    paper_id: int | None = None,
    source_format: str | None = None,
    toc_count: int = 0,
    bundle_mtime_ns: int | None = None,
    manifest_sha256: str | None = None,
    updated_at: str,
) -> dict:
    return {
        "cnki_id": cnki_id,
        "paper_id": paper_id,
        "db_code": db_code,
        "item_key": item_key,
        "state": "corrupt",
        "reading_ready": 0,
        "pdf_state": "missing",
        "caj_state": "missing",
        "document_state": "missing",
        "document_version": None,
        "source_format": source_format,
        "toc_count": int(toc_count or 0),
        "error_code": error_code,
        "bundle_mtime_ns": bundle_mtime_ns,
        "manifest_sha256": manifest_sha256,
        "updated_at": updated_at,
    }


def _inspect_bundle(
    provider: LocalBundleProvider,
    root: Path,
    db_code: str,
    target: Path,
    *,
    existing_cnki_id: str | None = None,
    updated_at: str | None = None,
) -> dict:
    """Inspect a single bundle directory on disk; isolate corruption per bundle."""
    stamp = updated_at or _now_iso()
    item_key = target.name
    fallback_id = existing_cnki_id or f"{db_code}:{item_key}"
    try:
        target_stat = target.lstat()
    except FileNotFoundError:
        return _corrupt_record(fallback_id, db_code, item_key, "bundle_not_found", updated_at=stamp)
    except OSError as exc:
        return _corrupt_record(fallback_id, db_code, item_key, _error_code_from_exc(exc), updated_at=stamp)

    if stat.S_ISLNK(target_stat.st_mode) or not stat.S_ISDIR(target_stat.st_mode):
        return _corrupt_record(
            fallback_id, db_code, item_key, "unsafe_bundle_directory",
            bundle_mtime_ns=target_stat.st_mtime_ns, updated_at=stamp,
        )

    prefix = Path("papers") / db_code / item_key
    manifest_rel = prefix / "manifest.json"
    manifest_mtime_ns = target_stat.st_mtime_ns
    manifest_sha256 = None
    try:
        raw_manifest = provider._bytes(manifest_rel, 4 * 1024**2)
        manifest_sha256 = hashlib.sha256(raw_manifest).hexdigest()
        try:
            manifest_mtime_ns = max(target_stat.st_mtime_ns, (target / "manifest.json").lstat().st_mtime_ns)
        except OSError:
            pass
    except FileNotFoundError:
        return _corrupt_record(
            fallback_id, db_code, item_key, "missing_manifest",
            bundle_mtime_ns=target_stat.st_mtime_ns, updated_at=stamp,
        )
    except (ResourceError, OSError) as exc:
        return _corrupt_record(
            fallback_id, db_code, item_key, _error_code_from_exc(exc),
            bundle_mtime_ns=target_stat.st_mtime_ns, updated_at=stamp,
        )

    try:
        manifest = json.loads(raw_manifest)
    except (ValueError, UnicodeError):
        return _corrupt_record(
            fallback_id, db_code, item_key, "invalid_bundle_json",
            bundle_mtime_ns=manifest_mtime_ns, manifest_sha256=manifest_sha256, updated_at=stamp,
        )
    if not isinstance(manifest, dict):
        return _corrupt_record(
            fallback_id, db_code, item_key, "invalid_bundle_json",
            bundle_mtime_ns=manifest_mtime_ns, manifest_sha256=manifest_sha256, updated_at=stamp,
        )

    raw_cnki_id = manifest.get("cnki_id")
    if not isinstance(raw_cnki_id, str):
        return _corrupt_record(
            fallback_id, db_code, item_key, "bundle_identity_mismatch",
            bundle_mtime_ns=manifest_mtime_ns, manifest_sha256=manifest_sha256, updated_at=stamp,
        )
    m_code, m_sep, m_key = raw_cnki_id.partition(":")
    if (
        manifest.get("schema_version") != 1
        or not m_sep
        or not m_key
        or m_code != db_code
        or manifest.get("db_code") != db_code
        or _safe_key(m_key) != item_key
        or manifest.get("item_key") != item_key
    ):
        return _corrupt_record(
            fallback_id, db_code, item_key, "bundle_identity_mismatch",
            bundle_mtime_ns=manifest_mtime_ns, manifest_sha256=manifest_sha256, updated_at=stamp,
        )

    paper_id = _coerce_paper_id(manifest.get("paper_id"))
    source_format = manifest.get("source_format") if isinstance(manifest.get("source_format"), str) else None
    toc_count = manifest.get("toc_count") if isinstance(manifest.get("toc_count"), int) else 0

    try:
        summary = provider.summary({"cnki_id": raw_cnki_id, "paper_id": manifest.get("paper_id")})
    except (ResourceError, OSError, ValueError, TypeError, KeyError) as exc:
        return _corrupt_record(
            raw_cnki_id, db_code, item_key, _error_code_from_exc(exc),
            paper_id=paper_id, source_format=source_format, toc_count=toc_count,
            bundle_mtime_ns=manifest_mtime_ns, manifest_sha256=manifest_sha256, updated_at=stamp,
        )

    resources = summary["resources"]
    return {
        "cnki_id": raw_cnki_id,
        "paper_id": paper_id,
        "db_code": db_code,
        "item_key": item_key,
        "state": summary["state"],
        "reading_ready": 1 if summary["reading_ready"] else 0,
        "pdf_state": resources["pdf"]["state"],
        "caj_state": resources["caj"]["state"],
        "document_state": resources["document"]["state"],
        "document_version": resources["document"].get("version"),
        "source_format": summary.get("source_format"),
        "toc_count": int(summary.get("toc_count") or 0),
        "error_code": None,
        "bundle_mtime_ns": manifest_mtime_ns,
        "manifest_sha256": manifest_sha256,
        "updated_at": stamp,
    }


_ROW_COLUMNS = (
    "cnki_id", "paper_id", "db_code", "item_key", "state", "reading_ready",
    "pdf_state", "caj_state", "document_state", "document_version",
    "source_format", "toc_count", "error_code", "bundle_mtime_ns",
    "manifest_sha256", "updated_at",
)
_COMPARE_COLUMNS = _ROW_COLUMNS[:-1]

_UPSERT_SQL = (
    "INSERT INTO resource_availability(" + ",".join(_ROW_COLUMNS) + ") "
    "VALUES(" + ",".join("?" for _ in _ROW_COLUMNS) + ") "
    "ON CONFLICT(cnki_id) DO UPDATE SET "
    + ",".join(f"{col}=excluded.{col}" for col in _ROW_COLUMNS[1:])
)


def _upsert_record(db: sqlite3.Connection, record: dict) -> None:
    # Avoid orphaned rows if a hashed-key directory changes identity or becomes corrupt.
    db.execute(
        "DELETE FROM resource_availability WHERE db_code=? AND item_key=? AND cnki_id<>?",
        (record["db_code"], record["item_key"], record["cnki_id"]),
    )
    db.execute(_UPSERT_SQL, tuple(record[col] for col in _ROW_COLUMNS))


def upsert_bundle_projection(raw_root, target, manifest=None, *, projection_path=None, publication=None) -> dict:
    """Atomically update or remove one bundle's availability projection row."""
    root = Path(raw_root).expanduser().resolve()
    db_path = resource_index_path(root, projection_path=projection_path)
    target_path = Path(target).expanduser()
    parent_resolved = target_path.parent.resolve()
    if not parent_resolved.is_relative_to(root):
        raise ValueError("bundle_path_escape")
    db_code = parent_resolved.name
    if db_code not in DB_CODES:
        raise ValueError("invalid_cnki_identity")
    item_key = target_path.name
    actual_target = parent_resolved / item_key
    stamp = _now_iso()

    with _writer(db_path) as db:
        existing = db.execute(
            "SELECT cnki_id FROM resource_availability WHERE db_code=? AND item_key=?",
            (db_code, item_key),
        ).fetchone()
        existing_cnki_id = existing["cnki_id"] if existing else (
            manifest.get("cnki_id") if isinstance(manifest, dict) and isinstance(manifest.get("cnki_id"), str) else None
        )
        exists_on_disk = actual_target.exists() or actual_target.is_symlink()
        if not exists_on_disk:
            with db:
                if existing_cnki_id:
                    db.execute(
                        "DELETE FROM resource_availability WHERE cnki_id=? OR (db_code=? AND item_key=?)",
                        (existing_cnki_id, db_code, item_key),
                    )
                else:
                    db.execute(
                        "DELETE FROM resource_availability WHERE db_code=? AND item_key=?",
                        (db_code, item_key),
                    )
                _save_meta(db, root, synced=False, stamp=stamp)
            return {"status": "removed", "cnki_id": existing_cnki_id, "path": str(db_path)}

        provider = LocalBundleProvider(root, projection_path=db_path)
        record = _inspect_bundle(
            provider, root, db_code, actual_target, existing_cnki_id=existing_cnki_id, updated_at=stamp
        )
        with db:
            _upsert_record(db, record)
            _save_meta(db, root, synced=False, stamp=stamp, publication=publication)
        return {"status": "upserted", "record": record, "path": str(db_path)}


def remove_bundle_projection(raw_root, cnki_id: str, *, projection_path=None) -> dict:
    """Atomically remove one bundle's projection row by cnki_id."""
    root = Path(raw_root).expanduser().resolve() if raw_root else None
    db_path = resource_index_path(root, projection_path=projection_path)
    if db_path is None:
        raise ValueError("raw_root_required")
    stamp = _now_iso()
    with _writer(db_path) as db:
        with db:
            cursor = db.execute("DELETE FROM resource_availability WHERE cnki_id=?", (cnki_id,))
            _save_meta(db, root, synced=False, stamp=stamp)
    return {"status": "removed", "cnki_id": cnki_id, "removed": cursor.rowcount, "path": str(db_path)}


def sync_resource_projection(raw_root, *, projection_path=None, force: bool = False) -> dict:
    """Full recoverable projection rebuild without directory-count or timeout caps."""
    root = Path(raw_root).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise ValueError("raw_root_unavailable")

    papers = root / "papers"
    papers_exists = False
    try:
        papers_stat = papers.lstat()
    except FileNotFoundError:
        papers_exists = False
    else:
        if stat.S_ISLNK(papers_stat.st_mode) or not stat.S_ISDIR(papers_stat.st_mode):
            raise ResourceError("unsafe_bundle_directory")
        papers_exists = True

    db_path = resource_index_path(root, projection_path=projection_path)
    provider = LocalBundleProvider(root, projection_path=db_path)

    with _writer(db_path) as db:
        existing_rows = {
            row["cnki_id"]: dict(row)
            for row in db.execute("SELECT * FROM resource_availability")
        }
        by_location = {
            (row["db_code"], row["item_key"]): cnki_id
            for cnki_id, row in existing_rows.items()
        }
        existing_count = len(existing_rows)

        # Empty mountpoint guard: refuse to wipe a populated projection when
        # raw_root/papers or all namespace directories disappeared unexpectedly.
        if existing_count > 0 and not force:
            if not papers_exists:
                raise ValueError("empty_mountpoint_guard")
            if not any((papers / code).exists() for code in DB_CODES):
                raise ValueError("empty_mountpoint_guard")

        seen: set[str] = set()
        scanned = added = updated = unchanged = 0
        pending_writes: list[dict] = []
        marked_partial = False

        def flush_batch():
            nonlocal marked_partial
            if not pending_writes:
                return
            with db:
                if not marked_partial:
                    db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('phase', 'partial')")
                    db.execute(
                        "DELETE FROM meta WHERE key IN ('total_bundles', 'ready_bundles', 'corrupt_bundles')"
                    )
                    marked_partial = True
                for rec in pending_writes:
                    _upsert_record(db, rec)
            pending_writes.clear()

        if papers_exists:
            for db_code in DB_CODES:
                sub = papers / db_code
                try:
                    sub_stat = sub.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(sub_stat.st_mode) or not stat.S_ISDIR(sub_stat.st_mode):
                    raise ResourceError("unsafe_bundle_directory")
                with os.scandir(sub) as entries:
                    names = sorted(
                        entry.name for entry in entries
                        if not (entry.name.endswith(".lock") or entry.name.startswith(".cnki-build-"))
                    )
                for name in names:
                    scanned += 1
                    target = sub / name
                    existing_id = by_location.get((db_code, name))
                    record = _inspect_bundle(provider, root, db_code, target, existing_cnki_id=existing_id)
                    cnki_id = record["cnki_id"]
                    seen.add(cnki_id)
                    prev = existing_rows.get(cnki_id)
                    if prev is None:
                        added += 1
                        pending_writes.append(record)
                    elif not force and all(prev[col] == record[col] for col in _COMPARE_COLUMNS):
                        unchanged += 1
                    else:
                        updated += 1
                        pending_writes.append(record)
                    if len(pending_writes) >= SYNC_BATCH_SIZE:
                        flush_batch()

        flush_batch()

        stale = set(existing_rows) - seen
        removed = len(stale)
        stamp = _now_iso()
        with db:
            if stale:
                stale_list = sorted(stale)
                for offset in range(0, len(stale_list), SYNC_BATCH_SIZE):
                    batch = stale_list[offset:offset + SYNC_BATCH_SIZE]
                    db.execute(
                        "DELETE FROM resource_availability WHERE cnki_id IN ("
                        + ",".join("?" for _ in batch) + ")",
                        batch,
                    )
            summary = _save_meta(db, root, synced=True, stamp=stamp)

    return {
        "status": "complete",
        "path": str(db_path),
        "scanned": scanned,
        "added": added,
        "updated": updated,
        "unchanged": unchanged,
        "removed": removed,
        "ready": summary["ready"],
        "missing": summary["missing"],
        "corrupt": summary["corrupt"],
        "total": summary["total"],
        "synced_at": stamp,
    }


def projection_status(raw_root=None, *, projection_path=None) -> dict:
    """Read-only availability projection health check. Never writes to disk."""
    base = {
        "state": "not_configured",
        "ready_bundles": 0,
        "total_bundles": 0,
        "corrupt_bundles": 0,
        "synced_at": None,
        "updated_at": None,
        "empty_library": False,
    }
    if raw_root is None and projection_path is None:
        return base

    root = Path(raw_root).expanduser().resolve() if raw_root else None
    db_path = resource_index_path(root, projection_path=projection_path)
    if db_path is None:
        return base

    if db_path.is_symlink():
        return {**base, "state": "unavailable"}

    if not db_path.exists():
        try:
            has_bundles = _has_any_bundle_dir(root)
        except (ResourceError, OSError):
            return {**base, "state": "unavailable"}
        return {**base, "state": "missing", "empty_library": not has_bundles}

    if not db_path.is_file():
        return {**base, "state": "unavailable"}

    if root is not None:
        try:
            root_info = root.lstat()
        except (FileNotFoundError, OSError):
            return {**base, "state": "unavailable"}
        if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
            return {**base, "state": "unavailable"}

    try:
        dir_snap = _dir_stat_snapshot(root)
    except (ResourceError, OSError):
        return {**base, "state": "unavailable"}

    db_tok = _stat_token(db_path)
    wal_tok = _stat_token(db_path.with_name(db_path.name + "-wal"))
    cache_key = (
        str(db_path),
        db_tok,
        wal_tok,
        str(root) if root is not None else None,
        tuple((k, tuple(v)) for k, v in sorted(dir_snap.items())),
    )
    if db_tok is not None:
        with _STATUS_CACHE_LOCK:
            cached = _STATUS_CACHE.get(cache_key)
            if cached is not None:
                _STATUS_CACHE.move_to_end(cache_key)
                return dict(cached)

    try:
        with snapshot_uri(db_path) as uri, _reader(uri) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"meta", "resource_availability"} <= tables:
                return {**base, "state": "unavailable"}
            cols = {r[1] for r in db.execute("PRAGMA table_info(resource_availability)")}
            if not {"cnki_id", "state", "reading_ready", "pdf_state", "caj_state", "document_state"} <= cols:
                return {**base, "state": "unavailable"}
            meta = dict(db.execute("SELECT key, value FROM meta"))
            if meta.get("phase") == "ready":
                total = _meta_int(meta, "total_bundles")
                ready = _meta_int(meta, "ready_bundles")
                corrupt = _meta_int(meta, "corrupt_bundles")
            else:
                total = ready = corrupt = None
            if total is None or ready is None or corrupt is None:
                counts = db.execute("""
                    SELECT COUNT(*) AS total,
                           SUM(CASE WHEN state='ready' THEN 1 ELSE 0 END) AS ready,
                           SUM(CASE WHEN state='corrupt' THEN 1 ELSE 0 END) AS corrupt
                    FROM resource_availability
                """).fetchone()
                total = int(counts["total"] or 0)
                ready = int(counts["ready"] or 0)
                corrupt = int(counts["corrupt"] or 0)
    except (sqlite3.Error, OSError):
        return {**base, "state": "unavailable"}

    synced_at = (meta.get("synced_at") or "").strip() or None

    stale = synced_at is None or meta.get("phase") == "partial"
    stored_raw = meta.get("dir_mtimes")
    stored_snap = None
    if stored_raw is not None:
        try:
            parsed_snap = json.loads(stored_raw)
        except ValueError:
            stale = True
        else:
            if isinstance(parsed_snap, dict):
                stored_snap = parsed_snap
            else:
                stale = True

    if root is not None:
        if dir_snap:
            if stored_snap is not None and stored_snap != dir_snap:
                stale = True
            ref_ns = _parse_iso_ns(meta.get("updated_at") or synced_at)
            max_dir_mtime_ns = max(entry[0] for entry in dir_snap.values())
            if ref_ns is not None and max_dir_mtime_ns > ref_ns + _STALE_CLOCK_GRACE_NS:
                stale = True
            elif stored_raw is None and ref_ns is None:
                stale = True
        elif total > 0 or bool(stored_snap):
            stale = True

    result = {
        "state": "stale" if stale else "ready",
        "ready_bundles": ready,
        "total_bundles": total,
        "corrupt_bundles": corrupt,
        "synced_at": synced_at,
        "updated_at": meta.get("updated_at"),
        "empty_library": False,
    }
    if db_tok is not None:
        with _STATUS_CACHE_LOCK:
            _STATUS_CACHE[cache_key] = dict(result)
            _STATUS_CACHE.move_to_end(cache_key)
            while len(_STATUS_CACHE) > 32:
                _STATUS_CACHE.popitem(last=False)
    return result


def summary_from_projection_row(paper_id, row: dict | None, *, absent: str = "missing") -> dict:
    """Format a resource_availability projection row into LocalBundleProvider.summary() shape."""
    if row is None:
        return {
            "state": absent,
            "reading_ready": False,
            "source_format": None,
            "toc_count": 0,
            "resources": {
                "caj": {"state": absent},
                "pdf": {"state": absent},
                "document": {"state": absent, "version": None},
            },
        }
    if row["state"] == "corrupt":
        return {
            "state": "unavailable",
            "reading_ready": False,
            "source_format": row.get("source_format"),
            "toc_count": int(row.get("toc_count") or 0),
            "error": row.get("error_code") or "corrupt_bundle",
            "resources": {
                "caj": {"state": row.get("caj_state") or "missing"},
                "pdf": {"state": row.get("pdf_state") or "missing"},
                "document": {
                    "state": row.get("document_state") or "missing",
                    "version": row.get("document_version"),
                },
            },
        }
    pdf_state = row["pdf_state"]
    pdf_info = {"state": pdf_state}
    if pdf_state == "ready":
        base = f"/api/cnki/papers/{paper_id}"
        pdf_info.update(
            download_url=base + "/files/pdf?download=1",
            reader_url=base + "/pdf/reader",
            resource_url=f"/api/resources/cnki/papers/{paper_id}/pdf",
            archive_prepare_url=ARCHIVE_PATH,
        )
    return {
        "state": row["state"],
        "reading_ready": bool(row["reading_ready"]),
        "source_format": row.get("source_format"),
        "toc_count": int(row.get("toc_count") or 0),
        "resources": {
            "caj": {"state": row["caj_state"]},
            "pdf": pdf_info,
            "document": {
                "state": row["document_state"],
                "version": row.get("document_version"),
            },
        },
    }


def query_projected_summaries(db_path: Path, papers, *, absent: str = "missing") -> dict[str, dict]:
    """Batch-read projected resource summaries for a page of papers (read-only)."""
    paper_list = list(papers)
    if not paper_list:
        return {}
    cnki_ids = list(dict.fromkeys(p["cnki_id"] for p in paper_list if p.get("cnki_id")))
    rows_by_id: dict[str, dict] = {}
    if cnki_ids:
        with snapshot_uri(db_path) as uri, _reader(uri) as db:
            for offset in range(0, len(cnki_ids), SYNC_BATCH_SIZE):
                batch = cnki_ids[offset:offset + SYNC_BATCH_SIZE]
                for row in db.execute(
                    "SELECT cnki_id, paper_id, db_code, item_key, state, reading_ready, "
                    "pdf_state, caj_state, document_state, document_version, source_format, "
                    "toc_count, error_code FROM resource_availability WHERE cnki_id IN ("
                    + ",".join("?" for _ in batch) + ")",
                    batch,
                ):
                    rows_by_id[row["cnki_id"]] = dict(row)
    return {
        p["cnki_id"]: summary_from_projection_row(str(p["paper_id"]), rows_by_id.get(p["cnki_id"]), absent=absent)
        for p in paper_list if p.get("cnki_id")
    }


def query_projected_ready_ids(db_path: Path) -> list[str]:
    """Read ready cnki_ids from the projection without scanning directories."""
    with snapshot_uri(db_path) as uri, _reader(uri) as db:
        return [
            row[0] for row in db.execute(
                "SELECT cnki_id FROM resource_availability WHERE state='ready' ORDER BY cnki_id"
            )
        ]


def main(argv=None) -> int:
    from ..compat import env_get
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=env_get("SIFTRA_CNKI_READER_CONFIG", "CIRDC_CNKI_READER_CONFIG"))
    sub = parser.add_subparsers(dest="command", required=True).add_parser("sync")
    sub.add_argument("--config", default=argparse.SUPPRESS)
    sub.add_argument("--raw-root", type=Path)
    sub.add_argument("--resource-index-path", type=Path)
    sub.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    config = json.loads(Path(args.config).expanduser().read_text(encoding="utf-8")) if args.config else {}
    raw_root = args.raw_root or config.get("raw_root")
    if not raw_root:
        parser.error("--raw-root or --config with raw_root is required")
    proj_path = args.resource_index_path or config.get("resource_index_path")
    result = sync_resource_projection(raw_root, projection_path=proj_path, force=args.force)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

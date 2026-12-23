"""Public reader for the independently produced cross-link database."""

import json
import os
import re
import sqlite3
import struct
import sys
from contextlib import closing
from pathlib import Path
from stat import S_ISREG
from threading import Lock

from pymysql import MySQLError
from starlette.routing import Route

from .arxiv import IDENTIFIER
from .cnki import CNKI_ID_RE, FILENAME_RE

NUMBER = re.compile(r"[0-9]{1,64}")
PUBLIC_DOI = re.compile(r"10\.[0-9]{4,9}/[A-Za-z0-9][A-Za-z0-9._;()+-]{0,254}")
MATCH_METHODS = {
    "l1_doi_exact", "l1_journal_ref_doi", "l1_explicit_arxiv_ref", "l2_title_author_fingerprint",
}
CATALOG_ERRORS = (OSError, RuntimeError, sqlite3.Error, MySQLError)
# Closing a separate descriptor can release this process's POSIX SQLite locks.
# Keep header probing and querying within one reader critical section.
_read_lock = Lock()


class CrossLinksUnavailable(RuntimeError):
    pass


def arxiv_identifier(value):
    if not isinstance(value, str) or not value.isascii():
        return None
    match = IDENTIFIER.fullmatch(value.strip().lower().removeprefix("arxiv:").strip())
    return match[1] if match else None


def valid_target(kind, value):
    if not isinstance(value, str):
        return False
    if kind == "arxiv":
        return arxiv_identifier(value) == value
    if kind == "ieee":
        return NUMBER.fullmatch(value) is not None
    if kind == "cnki":
        return bool((CNKI_ID_RE.fullmatch(value) or FILENAME_RE.fullmatch(value)) and ".." not in value)
    return False


def public_link(row):
    method = row["match_method"]
    link = {
        "target_kind": row["target_kind"], "target_id": row["target_id"],
        "relation_type": row["relation_type"], "verified": 1,
        "match_method": method if method in MATCH_METHODS else "verified",
        "confidence": row["confidence"],
    }
    try:
        evidence = json.loads(row["evidence_json"] or "{}")
    except (ValueError, TypeError, RecursionError):
        return link
    if isinstance(evidence, dict):
        # Journal-reference DOI matches use raw_token in the producer schema.
        doi = evidence.get("raw_token" if method == "l1_journal_ref_doi" else "doi")
        if isinstance(doi, str) and PUBLIC_DOI.fullmatch(doi):
            link["doi"] = doi
    return link


def _pin_wal(stream):
    """Keep a SQLite writer from removing its WAL while the reader opens it."""
    if not sys.platform.startswith("linux"):
        raise CrossLinksUnavailable("live_wal_lock_unavailable")
    import fcntl

    command = getattr(fcntl, "F_OFD_SETLK", None)
    if command is None:
        # Some Python builds omit the Linux constant despite kernel support.
        if os.uname().machine not in ("x86_64", "aarch64"):
            raise CrossLinksUnavailable("live_wal_lock_unavailable")
        command = 37
    # SQLite's shared rollback lock is compatible with other readers and blocks
    # the exclusive lock required to remove the WAL. OFD locks belong to this
    # descriptor and do not interfere with SQLite's process-scoped reader locks.
    fcntl.fcntl(stream, command, struct.pack("@hhqqi4x", fcntl.F_RDLCK, os.SEEK_SET, 0x40000002, 510, 0))


def _rows(uri, source_kind, source_id):
    with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='paper_cross_links' AND type='table'").fetchone():
            return []
        return db.execute(
            """SELECT target_kind,target_id,relation_type,match_method,confidence,
                      CASE WHEN length(evidence_json)<=4096 THEN evidence_json END AS evidence_json
               FROM paper_cross_links
               WHERE source_kind=? AND source_id=? AND verified=1 AND confidence BETWEEN 0 AND 1
                 AND relation_type IN ('preprint_of','published_as','cites','cited_by')
               ORDER BY CASE WHEN relation_type IN ('preprint_of','published_as') THEN 0 ELSE 1 END,
                        relation_type, confidence DESC, target_kind, target_id""",
            (source_kind, source_id),
        ).fetchall()


def lookup(source_kind, source_id):
    from ..compat import env_get
    configured = (env_get("SIFTRA_CROSS_LINKS_DB", "CIRDC_CROSS_LINKS_DB", "") or "").strip()
    if not configured:
        return []
    try:
        path = Path(configured).expanduser().resolve()
        if not S_ISREG(path.stat().st_mode):
            raise CrossLinksUnavailable("invalid_cross_links_file")
        wal = path.with_name(path.name + "-wal")
        shm = path.with_name(path.name + "-shm")
        uri = path.as_uri() + "?mode=ro"
        with _read_lock, path.open("rb") as stream:
            stamp = os.fstat(stream.fileno())
            wal_mode = stream.read(20)[18:20] == b"\x02\x02"
            snapshot = wal_mode and not wal.exists()
            if wal_mode and not snapshot:
                _pin_wal(stream)
                snapshot = not wal.exists()
            if snapshot:
                uri += "&immutable=1"
            elif wal_mode:
                if not wal.is_file() or not shm.is_file() or not os.path.samestat(stamp, path.stat()):
                    raise CrossLinksUnavailable("invalid_cross_links_sidecars")
                uri += "&readonly_shm=1"
            rows = _rows(uri, source_kind, source_id)
            if snapshot:
                after = path.stat()
                if wal.exists() or not os.path.samestat(stamp, after) or (stamp.st_size, stamp.st_mtime_ns) != (
                        after.st_size, after.st_mtime_ns):
                    raise CrossLinksUnavailable("cross_links_snapshot_changed")
    except FileNotFoundError:
        return []
    except (OSError, ValueError, sqlite3.Error) as error:
        raise CrossLinksUnavailable("cross_links_unavailable") from error
    return [public_link(row) for row in rows if valid_target(row["target_kind"], row["target_id"])]


def routes(catalog, directory, response):
    def read_links(source_kind, source_id, target_kind, enrich):
        try:
            links = lookup(source_kind, source_id)
        except CrossLinksUnavailable:
            return response({"error": "cross_links_unavailable"}, 503)
        ids = list(dict.fromkeys(link["target_id"] for link in links if link["target_kind"] == target_kind))
        if ids and enrich:
            try:
                targets = enrich(ids)
            except CATALOG_ERRORS:
                # Bibliographic enrichment is optional even for a verified link.
                targets = {}
            for link in links:
                if link["target_kind"] == target_kind and link["target_id"] in targets:
                    link.update(targets[link["target_id"]])
        return response({"links": links})

    def ieee(request):
        number = request.path_params["number"]
        if not NUMBER.fullmatch(number):
            return response({"error": "invalid_number"}, 400)
        return read_links("ieee", number, "arxiv", catalog.cross_link_targets if catalog is not None else None)

    def ieee_targets(ids):
        return {number: {"target_title": item["title"], "target_year": item["year"],
                         "target_publication": item["publication"]}
                for number, item in directory.ieee(ids, include_publication=True).items()}

    def arxiv(request):
        paper_id = request.path_params["paper_id"]
        if catalog is None or not 0 < paper_id < 2**64:
            return response({"error": "not_found"}, 404)
        try:
            paper = catalog.paper(paper_id=paper_id)
        except CATALOG_ERRORS:
            return response({"error": "arxiv_catalog_unavailable"}, 503)
        if not paper or paper.get("deleted"):
            return response({"error": "not_found"}, 404)
        source_id = arxiv_identifier(paper.get("arxiv_id"))
        if source_id is None:
            return response({"error": "arxiv_catalog_unavailable"}, 503)
        return read_links("arxiv", source_id, "ieee", ieee_targets)

    return [Route("/api/papers/{number}/cross-links", ieee),
            Route("/api/arxiv/papers/{paper_id:int}/cross-links", arxiv)]

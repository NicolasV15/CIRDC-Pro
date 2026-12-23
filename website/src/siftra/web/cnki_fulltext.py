"""Standalone CNKI paragraph index. Only explicit bundle builds and sync open a writer."""
import argparse
import base64
import fcntl
import json
import os
import re
import sqlite3
import unicodedata
from contextlib import closing, contextmanager
from pathlib import Path

from .cnki import (
    CJK_CHAR,
    METRIC_SORTS,
    SEGMENT,
    Catalog,
    _data,
    _describe,
    _fold,
    _fts_expression,
    _native_column,
    _normalize,
    _parse_query,
    _tokenize,
)
from .cnki_bundle.extractor import PUA
from .fulltext import fingerprint, now
from .fulltext import passages as extract_passages
from .query import excerpt, merge


def fulltext_path(config):
    if config.get("fulltext_sqlite_path"):
        return Path(config["fulltext_sqlite_path"]).expanduser().resolve()
    if config.get("index_path"):
        return Path(config["index_path"]).expanduser().resolve().with_name("cnki-fulltext.sqlite")
    if config.get("raw_root"):
        return Path(config["raw_root"]).expanduser().resolve() / "cnki-fulltext.sqlite"
    return None


@contextmanager
def _snapshot_uri(path):
    """A checkpointed index can be served without creating SQLite WAL sidecars.

    Pin the checkpoint with the writer's lock while using immutable mode. During
    sync (or recovery with a live WAL), let SQLite read the committed WAL normally.
    """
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


@contextmanager
def _reader(uri):
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS documents(paper_id INTEGER PRIMARY KEY, cnki_id TEXT NOT NULL,
            render_version TEXT NOT NULL, passages INTEGER NOT NULL, indexed_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_cnki_ft_docs_cnki_id ON documents(cnki_id);
        CREATE TABLE IF NOT EXISTS passages(id INTEGER PRIMARY KEY, paper_id INTEGER NOT NULL,
            ordinal INTEGER NOT NULL, kind TEXT NOT NULL, section TEXT NOT NULL, section_id TEXT,
            text TEXT NOT NULL, fts_text TEXT NOT NULL, UNIQUE(paper_id, ordinal));
        CREATE INDEX IF NOT EXISTS idx_cnki_ft_passages_paper ON passages(paper_id, ordinal);
        CREATE VIRTUAL TABLE IF NOT EXISTS passage_search USING fts5(fts_text,
            content='passages', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
        CREATE TRIGGER IF NOT EXISTS passages_ai AFTER INSERT ON passages BEGIN
            INSERT INTO passage_search(rowid,fts_text) VALUES(new.id,new.fts_text);
        END;
        CREATE TRIGGER IF NOT EXISTS passages_ad AFTER DELETE ON passages BEGIN
            INSERT INTO passage_search(passage_search,rowid,fts_text) VALUES('delete',old.id,old.fts_text);
        END;
        CREATE TRIGGER IF NOT EXISTS passages_au AFTER UPDATE ON passages BEGIN
            INSERT INTO passage_search(passage_search,rowid,fts_text) VALUES('delete',old.id,old.fts_text);
            INSERT INTO passage_search(rowid,fts_text) VALUES(new.id,new.fts_text);
        END;
    """)


@contextmanager
def _writer(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with closing(sqlite3.connect(path)) as db:
            # Reject a misconfigured path before changing another catalog's journal or schema.
            has_tables = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone()
            if has_tables and "render_version" not in {r[1] for r in db.execute("PRAGMA table_info(documents)")}:
                raise ValueError("not_cnki_fulltext_index")
            db.execute("PRAGMA journal_mode=WAL")
            initialize(db)
            yield db
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _unchanged(db, paper_id, cnki_id, version):
    row = db.execute("SELECT passages FROM documents WHERE paper_id=? AND cnki_id=? AND render_version=?",
                     (paper_id, cnki_id, version)).fetchone()
    if row is not None:
        return {"paper_id": paper_id, "status": "unchanged", "passages": row[0]}
    return None


def index_paper(db, *, paper_id, cnki_id, render_version, html, force=False):
    if not force and (previous := _unchanged(db, paper_id, cnki_id, render_version)):
        return previous
    return _index_passages(db, paper_id, cnki_id, render_version, extract_passages(html))


def extract_pdf_page_passages(pdf_pages_doc):
    rows = []
    for entry in pdf_pages_doc["pages"]:
        page = entry["page"]
        for text in re.split(r"\n\s*\n", entry["text"]):
            text = text.strip()
            if text and not PUA.search(text):
                rows.append({"ordinal": len(rows), "kind": "pdf_page", "section": entry.get("section") or f"第 {page} 页",
                             "section_id": f"page={page}", "text": text})
    return rows


def index_pdf_pages(db, *, paper_id, cnki_id, render_version, pdf_pages_doc, force=False):
    if not force and (previous := _unchanged(db, paper_id, cnki_id, render_version)):
        return previous
    rows = extract_pdf_page_passages(pdf_pages_doc)
    return _index_passages(db, paper_id, cnki_id, render_version, rows) if rows else None


def _index_passages(db, paper_id, cnki_id, render_version, rows):
    with db:
        db.execute("DELETE FROM passages WHERE paper_id=?", (paper_id,))
        db.executemany("INSERT INTO passages(paper_id,ordinal,kind,section,section_id,text,fts_text) VALUES(?,?,?,?,?,?,?)",
                       ((paper_id, r["ordinal"], r["kind"], r["section"], r["section_id"], r["text"],
                         " ".join(_tokenize(r["text"]))) for r in rows))
        db.execute("""INSERT INTO documents(paper_id,cnki_id,render_version,passages,indexed_at) VALUES(?,?,?,?,?)
                      ON CONFLICT(paper_id) DO UPDATE SET cnki_id=excluded.cnki_id,
                      render_version=excluded.render_version, passages=excluded.passages,indexed_at=excluded.indexed_at""",
                   (paper_id, cnki_id, render_version, len(rows), now()))
    return {"paper_id": paper_id, "status": "indexed", "passages": len(rows)}


def _index_manifest(db, target, manifest, paper_id, force=False):
    version = manifest.get("active_render_id")
    if not paper_id or not version:
        return None
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", version):
        raise ValueError("invalid_render_version")
    html_ready = "ready" in (manifest.get("reading_state"), manifest.get("resources", {}).get("document", {}).get("state"))
    path = target / "derived" / version / ("content.html" if html_ready else "pdf_pages.json")
    if not path.resolve().is_relative_to(target.resolve()):
        raise ValueError("bundle_path_escape")
    paper_id = int(paper_id)
    try:
        if path.stat().st_size == 0:
            return None
        # Render directories are immutable. A sync of an unchanged library reads only manifests.
        if not force and (previous := _unchanged(db, paper_id, manifest["cnki_id"], version)):
            return previous
        if not html_ready:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("pages"):
                return index_pdf_pages(db, paper_id=paper_id, cnki_id=manifest["cnki_id"],
                                       render_version=version, pdf_pages_doc=data, force=True)
            return None
        html = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    if html.strip():
        return index_paper(db, paper_id=paper_id, cnki_id=manifest["cnki_id"], render_version=version,
                           html=html, force=True)
    return None


def _save_status(db):
    docs, count = db.execute("SELECT COUNT(*),COALESCE(SUM(passages),0) FROM documents").fetchone()
    stamp = now()
    values = {"phase": "ready", "documents": docs, "passages": count, "synced_at": stamp, "checked_at": stamp}
    db.executemany("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", values.items())
    return docs, count


def index_bundle(fulltext_sqlite_path, target, *, paper_id):
    target = Path(target)
    with _writer(Path(fulltext_sqlite_path).expanduser().resolve()) as db:
        manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
        result = _index_manifest(db, target, manifest, paper_id)
        with db:
            if result is None:
                db.execute("DELETE FROM passages WHERE paper_id=?", (paper_id,))
                db.execute("DELETE FROM documents WHERE paper_id=?", (paper_id,))
            _save_status(db)
        return result


def _catalog_ids(config):
    if config.get("index_path") and Path(config["index_path"]).expanduser().is_file():
        with _reader(Path(config["index_path"]).expanduser().resolve().as_uri() + "?mode=ro") as db:
            if config.get("database_id"):
                identity = db.execute("SELECT database_id,schema_version FROM identity").fetchone()
                if not identity or tuple(identity) != (config["database_id"], 1):
                    raise ValueError("cnki_index_identity_mismatch")
            return dict(db.execute("SELECT cnki_id,id FROM documents WHERE deleted=0"))
    if config.get("mysql"):
        catalog = Catalog(config)
        with catalog.reader() as read:
            return {r["cnki_id"]: r["id"] for r in read(f"SELECT id,cnki_id FROM {catalog.table} WHERE deleted=0")}
    return None


def _sync_manifests(root, *, require_papers):
    # glob can silently skip unreadable directories. Finish discovery before
    # indexing any bundle so a partial scan cannot replace or prune valid rows.
    papers = root / "papers"
    try:
        available = set(os.listdir(papers))
    except FileNotFoundError:
        if require_papers:
            raise
        return []

    manifests = []
    for code in ("CDFD", "CMFD", "CDMD", "CNKI"):
        if code not in available:
            continue
        paths = []
        with os.scandir(papers / code) as entries:
            for entry in entries:
                if not entry.is_dir():
                    continue
                path = Path(entry.path) / "manifest.json"
                try:
                    path.stat()
                except FileNotFoundError:
                    # Only a missing manifest under a visible bundle is conclusive.
                    path.parent.stat()
                    continue
                paths.append(path)
        manifests.extend(sorted(paths))
    # An unmounted volume can leave an accessible but empty mount point.
    if require_papers and not manifests:
        raise RuntimeError("cnki_fulltext_source_empty")
    return manifests


def sync(config_or_path, *, force=False):
    config = config_or_path if isinstance(config_or_path, dict) else json.loads(Path(config_or_path).read_text(encoding="utf-8"))
    root = Path(config["raw_root"]).expanduser().resolve(strict=True)
    ft_path = fulltext_path(config)
    with _writer(ft_path) as db:
        existing = db.execute("SELECT 1 FROM documents LIMIT 1").fetchone()
        manifests = _sync_manifests(root, require_papers=existing is not None)
        catalog_ids = _catalog_ids(config)
        seen, counts = set(), {"indexed": 0, "unchanged": 0}
        for manifest_path in manifests:
            if not manifest_path.resolve().is_relative_to(root):
                raise ValueError("bundle_path_escape")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            paper_id = catalog_ids.get(manifest["cnki_id"]) if catalog_ids is not None else manifest.get("paper_id")
            result = _index_manifest(db, manifest_path.parent, manifest, paper_id, force)
            if result:
                seen.add(result["paper_id"])
                counts[result["status"]] += 1
        stale = {r[0] for r in db.execute("SELECT paper_id FROM documents")} - seen
        with db:
            for paper_id in stale:
                db.execute("DELETE FROM passages WHERE paper_id=?", (paper_id,))
                db.execute("DELETE FROM documents WHERE paper_id=?", (paper_id,))
            docs, passages = _save_status(db)
    return {"status": "complete", **counts, "removed": len(stale), "documents": docs, "passages": passages, "path": str(ft_path)}


sync_from_config = sync


def status(config):
    path = fulltext_path(config)
    if not path or not path.is_file():
        return {"enabled": False, "phase": "missing", "documents": 0, "passages": 0, "synced_at": None}
    with _snapshot_uri(path) as uri, _reader(uri) as db:
        meta = dict(db.execute("SELECT key,value FROM meta"))
        docs, count = db.execute("SELECT COUNT(*),COALESCE(SUM(passages),0) FROM documents").fetchone()
        return {"enabled": True, "phase": meta.get("phase", "ready"), "documents": docs, "passages": count,
                "synced_at": meta.get("synced_at")}


def _token_spans(text):
    normalized = _normalize(text)
    offsets = None
    if normalized != text:
        # Preserve source offsets across compatibility expansions, e.g. ligatures and full-width Latin.
        offsets, chunks = [], []
        i = 0
        while i < len(text):
            end = i + 1
            while end < len(text) and unicodedata.combining(text[end]):
                end += 1
            chunk = _normalize(text[i:end])
            chunks.append(chunk)
            offsets.extend([(i, end)] * len(chunk))
            i = end
        normalized = "".join(chunks)
    for segment in SEGMENT.finditer(normalized):
        for match in re.finditer(r"[A-Za-z0-9]+|[^\x00-\x7f]", segment[0]):
            start, end = segment.start() + match.start(), segment.start() + match.end()
            yield (offsets[start][0] if offsets else start, offsets[end - 1][1] if offsets else end, _fold(match[0]))


def locate_passage_ranges(text, groups):
    spans = list(_token_spans(text))
    tokens = tuple(s[2] for s in spans)
    ranges = []
    for group in groups:
        before = len(ranges)
        for alt in group["alternatives"]:
            for start, token in enumerate(tokens):
                end = start + len(alt)
                if token == alt[0] and tokens[start:end] == alt:
                    ranges.append((spans[start][0], spans[end - 1][1], " ".join(alt)))
        if len(ranges) == before:
            return None
    return ranges


def _plan(query, terms):
    groups = _parse_query(query, terms, compound_concepts=True)
    if query.strip() and not groups:
        raise ValueError("invalid_query")
    alternatives = []
    for group in groups:
        options = []
        for alt in group["alternatives"]:
            options.append(" ".join(alt))
            if len(alt) > 1 and all(CJK_CHAR.fullmatch(token) for token in alt):
                options.append("".join(alt))
        alternatives.append(options)
    return groups, {"terms": terms, "groups": _describe(groups), "match": "terms", "alternatives": alternatives}


def _hit(row, ranges):
    ex = excerpt(row["text"], ranges, width=260)
    return {**{k: row[k] for k in ("ordinal", "kind", "section", "section_id", "text", "version")},
            "fingerprint": fingerprint(row["text"]), "match": "terms", "snippet": ex["text"],
            "highlights": ex["highlights"], "ranges": merge(ranges), "excerpt": ex}


def paper_passages(config, paper_id, *, cnki_id=None, q="", terms="expand", offset=0, limit=50):
    groups, plan = _plan(q, terms)
    result = {"paper_id": str(paper_id), "number": str(paper_id), "state": "disabled", "version": None,
              "items": [], "total": 0, "next_offset": None, "query": plan}
    path = fulltext_path(config)
    if not path or not path.is_file():
        return result
    with _snapshot_uri(path) as uri, _reader(uri) as db:
        doc = db.execute("SELECT render_version,cnki_id FROM documents WHERE paper_id=?", (paper_id,)).fetchone()
        if not doc or (cnki_id is not None and doc["cnki_id"] != cnki_id):
            return {**result, "state": "not_indexed"}
        result.update(state="indexed", version=doc[0])
        if groups:
            rows = db.execute("""SELECT p.*, ? AS version FROM passage_search JOIN passages p ON p.id=passage_search.rowid
                                 WHERE passage_search MATCH ? AND p.paper_id=? ORDER BY p.ordinal""",
                              (doc[0], _fts_expression(groups), paper_id))
            for row in rows:
                ranges = locate_passage_ranges(row["text"], groups)
                if ranges:
                    if offset <= result["total"] < offset + limit:
                        result["items"].append(_hit(row, ranges))
                    result["total"] += 1
            if offset + limit < result["total"]:
                result["next_offset"] = offset + limit
    return result


def search_body(catalog, query, *, limit, offset, signature, sort, view, top, terms, totals, **filters):
    groups, plan = _plan(query, terms)
    coverage = status(catalog.config)
    result = {"scope": "fulltext", "query": plan, "items": [], "total": None if totals == "defer" else 0,
              "total_exact": True, "partial": False, "next_cursor": None, "fulltext": coverage}
    has_fulltext = filters.get("has_fulltext") or ""
    proj_mode, projection = catalog._search_projection(has_fulltext)
    if has_fulltext:
        result.update(projection)
    if not groups or not coverage["enabled"]:
        return result

    with _snapshot_uri(fulltext_path(catalog.config)) as uri, \
            catalog._search_index(proj_mode, required=bool(has_fulltext)) as (db, proj_mode):
        indexed = catalog._taxonomy_filter_state(db, filters)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(documents)")}
        where, values = catalog._search_filters(columns, **filters, indexed=indexed,
                                                resource_projection_state=proj_mode)
        db.execute("ATTACH DATABASE ? AS ft", (uri,))
        if totals == "only":
            rows = db.execute(
                "SELECT p.paper_id, p.text "
                "FROM ft.passage_search JOIN ft.passages p ON p.id=passage_search.rowid "
                "JOIN ft.documents f ON f.paper_id=p.paper_id JOIN main.documents d ON d.id=f.paper_id AND d.cnki_id=f.cnki_id "
                "WHERE passage_search MATCH ? AND " + " AND ".join(where),
                (_fts_expression(groups), *values),
            )
            seen = set()
            for row in rows:
                pid = row["paper_id"]
                if pid in seen:
                    continue
                if locate_passage_ranges(row["text"], groups):
                    seen.add(pid)
            result["total"] = len(seen)
            return result
        metric = _native_column(columns, METRIC_SORTS[sort]) if sort in METRIC_SORTS else "NULL"
        # FTS5 rank must be read per hit. SQLite disallows MIN(bm25(...)) in grouped queries.
        rows = db.execute(f"""SELECT p.paper_id, p.ordinal, p.kind, p.section, p.section_id, p.text,
            f.render_version AS version, d.degree_year, rank AS score, {metric} AS metric
            FROM ft.passage_search JOIN ft.passages p ON p.id=passage_search.rowid
            JOIN ft.documents f ON f.paper_id=p.paper_id JOIN main.documents d ON d.id=f.paper_id AND d.cnki_id=f.cnki_id
            WHERE passage_search MATCH ? AND """ + " AND ".join(where), (_fts_expression(groups), *values))
        papers = {}
        for row in rows:
            ranges = locate_passage_ranges(row["text"], groups)
            if not ranges:
                continue
            pid = row["paper_id"]
            paper = papers.setdefault(pid, {"id": pid, "year": row["degree_year"] or 0, "count": 0,
                                           "best": row["score"], "metric": row["metric"], "hits": []})
            paper["count"] += 1
            paper["best"] = min(paper["best"], row["score"])
            # Every verified hit covers all groups. Prefer non-heading leaves, then document order.
            key = (row["kind"] == "heading", row["ordinal"])
            hits = paper["hits"]
            if len(hits) < 3 or key < hits[-1][0]:
                hits.append((key, row, ranges))
                hits.sort(key=lambda entry: entry[0])
                del hits[3:]
        if totals != "defer":
            result["total"] = len(papers)
        def order(paper):
            year_order = (-paper["year"], -paper["id"])
            if sort == "relevance" or view == "top":
                return (-paper["count"], paper["best"], *year_order)
            if sort in METRIC_SORTS:
                metric = paper["metric"]
                return (metric is None, -(metric or 0), *year_order)
            return year_order
        limit = top if view == "top" else limit
        page = sorted(papers.values(), key=order)[offset:offset + limit]
        page_ids = [paper["id"] for paper in page]
        tracks = catalog._indexed_tracks(lambda sql, args: db.execute(sql, args).fetchall(), page_ids) if indexed else {}
        detail_by_id = {}
        if page_ids:
            placeholders = ",".join("?" for _ in page_ids)
            if proj_mode in ("ready", "stale"):
                from .cnki_resource_index import summary_from_projection_row
                # Report the same availability that selected the hit, even during drift.
                detail_sql = (f"SELECT d.id AS _paper_id, d.document, r.* FROM main.documents d "
                              f"LEFT JOIN res.resource_availability r ON r.cnki_id=d.cnki_id WHERE d.id IN ({placeholders})")
            else:
                detail_sql = f"SELECT id AS _paper_id, document FROM main.documents WHERE id IN ({placeholders})"
            for row in db.execute(detail_sql, tuple(page_ids)):
                detail_by_id[row["_paper_id"]] = row
        for position, paper in enumerate(page, offset + 1):
            pid = paper["id"]
            row = detail_by_id[pid]
            if proj_mode in ("ready", "stale"):
                summary = summary_from_projection_row(str(pid), dict(row) if row["state"] else None)
            elif proj_mode == "not_configured":
                from .cnki_resource_index import summary_from_projection_row
                summary = summary_from_projection_row(str(pid), None, absent="not_configured")
            elif proj_mode == "empty":
                from .cnki_resource_index import summary_from_projection_row
                summary = summary_from_projection_row(str(pid), None, absent="missing")
            else:
                summary = None
            item = catalog._format_detail(pid, _data(row["document"]), tracks.get(pid), resource_summary=summary)
            item.update(number=str(pid), year=item["degree_year"], match_count=paper["count"], passage_total=paper["count"],
                        passages=[_hit(hit_row, hit_ranges) for _, hit_row, hit_ranges in paper["hits"]])
            if view == "top":
                item["position"] = position
            result["items"].append(item)
        if view != "top" and offset + limit < len(papers):
            result["next_cursor"] = base64.urlsafe_b64encode(json.dumps({"q": signature, "offset": offset + limit}).encode()).decode()
    return result


def main(argv=None):
    from ..compat import env_get
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=env_get("SIFTRA_CNKI_READER_CONFIG", "CIRDC_CNKI_READER_CONFIG"))
    sub = parser.add_subparsers(dest="command", required=True).add_parser("sync")
    sub.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    if not args.config:
        parser.error("--config is required")
    print(json.dumps(sync(args.config, force=args.force)))


if __name__ == "__main__":
    main()

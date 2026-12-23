"""Read-only adapter for the independently maintained arXiv catalog."""

import base64
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import pymysql
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

from .query import ARXIV_IDENTIFIER as IDENTIFIER
from .query import arxiv_doi_identifier, strip_identifier_wrappers

# Archives whose subject classes are written ARCHIVE.CLASS; filtering by one matches every class.
ARCHIVES = frozenset(("astro-ph", "cond-mat", "cs", "econ", "eess", "math", "nlin", "physics", "q-bio", "q-fin", "stat"))


def resolve(value):
    from urllib.parse import unquote, urlsplit

    value = strip_identifier_wrappers(value)
    if doi := arxiv_doi_identifier(value):
        return doi
    value = re.sub(r"^arxiv:\s*", "", value.lower())
    if "://" in value:
        url = urlsplit(value)
        if url.scheme not in ("http", "https") or url.hostname not in ("arxiv.org", "www.arxiv.org", "export.arxiv.org"):
            raise ValueError("invalid_identifier")
        value = re.sub(r"^/(?:abs|pdf|src|html)/", "", unquote(url.path).lower()).removesuffix(".pdf")
    match = IDENTIFIER.fullmatch(value)
    if not match:
        raise ValueError("invalid_identifier")
    return match[1], int(match[2]) if match[2] else None


def _submission_date(raw):
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(raw)
        except (ValueError, TypeError) as error:
            raise RuntimeError("arxiv_submission_date_invalid") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


# arXiv metadata spells accented Latin letters with TeX macros (``Mart\'in``, ``Dim\v{s}a``), which the
# index tokenizes as separate words. Accents written as symbols may be braced (``\'{\i}n``) or not.
SYMBOL_ACCENTS = {"\u0300", "\u0301", "\u0302", "\u0303", "\u0304", "\u0307", "\u0308"}
LETTER_ACCENTS = {"\u0306": "u", "\u030a": "r", "\u030b": "H", "\u030c": "v", "\u0327": "c", "\u0328": "k"}
SPECIAL_LETTERS = {"ø": "o", "Ø": "O", "ß": "ss", "ł": "l", "Ł": "L", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "å": "aa", "Å": "AA"}


def tex_spellings(word):
    """Token sequences of a Unicode word as arXiv's TeX-encoded metadata spells it; empty when unaccented."""
    import unicodedata

    from .query import tokens

    if not any(ord(char) > 127 for char in word):
        return []
    results = []
    for braced in (False, True):
        text = ""
        for char in unicodedata.normalize("NFC", word):
            if char in SPECIAL_LETTERS:
                text += " " + SPECIAL_LETTERS[char] + " "
                continue
            base, *marks = unicodedata.normalize("NFD", char)
            letters = [LETTER_ACCENTS[mark] for mark in marks if mark in LETTER_ACCENTS]
            if letters:
                text += " " + " ".join(letters) + " " + base + " "
            elif any(mark in SYMBOL_ACCENTS for mark in marks):
                text += " " + base + (" " if braced else "")
            else:
                text += char
        spelled = tuple(tokens(text))
        if spelled != tuple(tokens(word)) and spelled not in results:
            results.append(spelled)
    return results


def with_tex_spellings(groups, query):
    """Add TeX-encoded alternatives for accented words so Unicode queries match TeX-encoded metadata."""
    from .query import TOKEN, fold, normalize

    spellings = {}
    for word in TOKEN.findall(normalize(query)):
        for spelled in tex_spellings(word):
            spellings.setdefault(fold(word), []).append(spelled)
    if not spellings:
        return groups
    for group in groups:
        alternatives = list(group["alternatives"])
        for alternative in group["alternatives"]:
            options = [()]
            for word in alternative:
                choices = [(word,), *spellings.get(word, [])]
                options = [prefix + choice for prefix in options for choice in choices][:8]
            alternatives += [option for option in options if option not in alternatives]
        group["alternatives"] = alternatives
    return groups


_IDENTITY_TTL = 60.0
_IDENTITY_CACHE = {}
_IDENTITY_LOCK = threading.Lock()


class Catalog:
    def __init__(self, profile):
        self.config = json.loads(Path(profile).read_text())
        if self.config["mysql"]["database"] == "cirdc":
            raise ValueError("arxiv_database_required")

    def _identity_cache_key(self):
        mysql = self.config["mysql"]
        return (
            mysql.get("host"),
            mysql.get("port"),
            mysql.get("unix_socket"),
            mysql.get("database"),
            mysql.get("user"),
            self.config.get("database_id"),
        )

    @contextmanager
    def connection(self):
        allowed = ("host", "port", "user", "password", "unix_socket", "database")
        with (
            closing(
                pymysql.connect(
                    **{k: v for k, v in self.config["mysql"].items() if k in allowed},
                    charset="utf8mb4",
                    cursorclass=pymysql.cursors.DictCursor,
                    connect_timeout=10,
                    read_timeout=30,
                )
            ) as db,
            db.cursor() as cur,
        ):
            cur.execute("SET TRANSACTION READ ONLY")
            cache_key = self._identity_cache_key()
            now = time.monotonic()
            with _IDENTITY_LOCK:
                verified_until = _IDENTITY_CACHE.get(cache_key, 0.0)
            if now >= verified_until:
                cur.execute("SELECT application,instance_id,schema_version FROM arxiv_identity WHERE singleton=1")
                identity = cur.fetchone()
                if (
                    not identity
                    or identity["application"] not in ("siftra-arxiv", "cirdc-arxiv")
                    or identity["instance_id"] != self.config["database_id"]
                    or identity["schema_version"] != 1
                ):
                    with _IDENTITY_LOCK:
                        _IDENTITY_CACHE.pop(cache_key, None)
                    raise RuntimeError("arxiv_identity_mismatch")
                with _IDENTITY_LOCK:
                    if len(_IDENTITY_CACHE) >= 256:
                        for key, expiry in list(_IDENTITY_CACHE.items()):
                            if expiry <= now:
                                _IDENTITY_CACHE.pop(key, None)
                    _IDENTITY_CACHE[cache_key] = now + _IDENTITY_TTL
            yield cur

    def paper(self, paper_id=None, arxiv_id=None):
        with self.connection() as cur:
            clause, key = ("id", paper_id) if paper_id is not None else ("arxiv_id", arxiv_id)
            cur.execute(
                "SELECT id,arxiv_id,title,authors_raw,abstract,document,deleted,oai_datestamp FROM papers WHERE "
                + clause
                + "=%s",
                (key,),
            )
            row = cur.fetchone()
            if not row:
                return None
            row["paper_id"] = str(row.pop("id"))
            row["metadata"] = {
                key: value
                for key, value in json.loads(row.pop("document")).items()
                if not key.endswith(("_ref", "_raw_ref"))
            }
            if row["oai_datestamp"]:
                row["oai_datestamp"] = str(row["oai_datestamp"])
            cur.execute(
                "SELECT version,version_date FROM versions WHERE paper_id=%s ORDER BY version",
                (row["paper_id"],),
            )
            row["versions"] = cur.fetchall()
            cur.execute("SELECT value FROM sync_state WHERE name='watermark'")
            watermark = cur.fetchone()
            row["metadata_coverage"] = {
                "scope": "metadata",
                "verified_through": json.loads(watermark["value"]).get("until") if watermark else None,
            }
            row["source"] = "arxiv"
            return row

    def papers_by_ids(self, paper_ids):
        """Batch-read papers and their observed versions by numeric paper_id."""
        ids = [int(pid) for pid in dict.fromkeys(str(p) for p in paper_ids) if re.fullmatch(r"[0-9]{1,64}", pid)]
        if not ids:
            return {}
        result = {}
        with self.connection() as cur:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                placeholders = ",".join("%s" for _ in chunk)
                cur.execute(
                    "SELECT p.id,p.arxiv_id,p.title,p.deleted,v.version,v.version_date "
                    "FROM papers p LEFT JOIN versions v ON v.paper_id=p.id "
                    "WHERE p.id IN (" + placeholders + ") ORDER BY p.id,v.version",
                    chunk,
                )
                for row in cur.fetchall():
                    pid = str(row["id"])
                    item = result.get(pid)
                    if item is None:
                        item = {
                            "paper_id": pid,
                            "arxiv_id": row["arxiv_id"],
                            "title": row["title"],
                            "deleted": row.get("deleted"),
                            "versions": [],
                            "source": "arxiv",
                        }
                        result[pid] = item
                    if row.get("version") is not None:
                        item["versions"].append(
                            {"version": row["version"], "version_date": row.get("version_date")}
                        )
        return result

    def with_submission_dates(self, items):
        """Hydrate only the requested page from normalized metadata, then v1 history."""
        if not items:
            return []
        identifiers = [int(item["paper_id"]) for item in items]
        with self.connection() as cur:
            cur.execute(
                "SELECT p.id,JSON_UNQUOTE(JSON_EXTRACT(p.document,'$.submitted_at')) AS submitted_at,"
                "v.version_date FROM papers p LEFT JOIN versions v ON v.paper_id=p.id AND v.version=1 "
                "WHERE p.id IN (" + ",".join("%s" for _ in identifiers) + ")",
                identifiers,
            )
            dates = {}
            for row in cur.fetchall():
                raw = row["submitted_at"]
                if raw in (None, "", "null"):
                    raw = row["version_date"]
                    source = "version_1"
                else:
                    source = "normalized_metadata"
                if raw:
                    dates[str(row["id"])] = (_submission_date(raw).isoformat(), source)
        return [{**item, "submitted_at": dates.get(str(item["paper_id"]), (None, None))[0],
                 "submitted_at_source": dates.get(str(item["paper_id"]), (None, None))[1]}
                for item in items]

    def cross_link_targets(self, identifiers):
        """Resolve verified arXiv targets in one read-only catalog query."""
        with self.connection() as cur:
            cur.execute(
                "SELECT p.id,p.arxiv_id,p.title,JSON_UNQUOTE(JSON_EXTRACT(p.document,'$.submitted_at')) AS submitted_at,"
                "v.version_date FROM papers p LEFT JOIN versions v ON v.paper_id=p.id AND v.version=1 "
                "WHERE p.arxiv_id IN (" + ",".join("%s" for _ in identifiers) + ") AND p.deleted=0",
                identifiers,
            )
            rows = cur.fetchall()
        result = {}
        for row in rows:
            target = {"target_paper_id": str(row["id"]), "target_title": row["title"]}
            raw = row["submitted_at"]
            raw = row["version_date"] if raw in (None, "", "null") else raw
            if raw:
                try:
                    date = _submission_date(raw)
                except RuntimeError:
                    pass  # An invalid optional date does not make the paper identity unusable.
                else:
                    target.update(target_submitted_at=date.isoformat(), target_year=date.year)
            result[row["arxiv_id"]] = target
        return result

    def index_connection(self):
        db = sqlite3.connect(
            Path(self.config["index_path"]).resolve().as_uri() + "?mode=ro", uri=True, timeout=5
        )
        try:
            if db.execute("SELECT database_id FROM identity").fetchall() != [(self.config["database_id"],)]:
                raise RuntimeError("arxiv_index_identity_mismatch")
            deadline = time.monotonic() + 8
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 20000)
            return db
        except BaseException:
            db.close()
            raise

    def overview(self):
        with closing(self.index_connection()) as db:
            count = db.execute("SELECT count(*) FROM metadata_docsize").fetchone()[0]
        return {
            "scope": "metadata",
            "indexed": count,
            "year_range": {"min": 1991, "max": datetime.now(timezone.utc).year},
        }

    @staticmethod
    def offset_cursor(
        query,
        offset,
        *,
        field="all",
        sort="relevance",
        view="",
        k="20",
        terms="expand",
        category="",
        year_from="",
        year_to="",
    ):
        """Encode a signed offset cursor matching search() without running a probe query."""
        categories = sorted({code.strip().lower() for code in category.split(",")}) if category else []
        if len(categories) > 1:
            category = ",".join(categories)
        low = int(year_from) if year_from else None
        high = int(year_to) if year_to else None
        top = int(k or 20)
        if view == "top":
            sort = "relevance"
        signature = hashlib.sha256(
            json.dumps([query, field, sort, view, top, terms, category, low, high]).encode()
        ).hexdigest()
        return base64.urlsafe_b64encode(json.dumps({"q": signature, "offset": int(offset)}).encode("utf-8")).decode("ascii")

    def search(
        self,
        query,
        limit=20,
        cursor=None,
        *,
        field="all",
        sort="relevance",
        view="",
        k="20",
        terms="expand",
        category="",
        year_from="",
        year_to="",
        totals="",
    ):
        from .query import describe, fts_expression, parse

        if (
            not 1 <= limit <= 100
            or field not in ("all", "title", "authors", "abstract", "categories")
            or sort not in ("relevance", "year")
            or view not in ("", "top")
            or terms not in ("", "expand", "exact")
            or totals not in ("", "only", "defer")
        ):
            raise ValueError("invalid_search_options")
        if (
            len(query) > 200
            or len(category) > 2048
            or category
            and any(not re.fullmatch("[A-Za-z0-9.-]{1,64}", code.strip()) for code in category.split(","))
        ):
            raise ValueError("invalid_query")
        categories = sorted({code.strip().lower() for code in category.split(",")}) if category else []
        if len(categories) > 32:
            raise ValueError("invalid_query")
        # Keep existing single-category cursors compatible; canonicalize multi-selection.
        if len(categories) > 1:
            category = ",".join(categories)
        low = int(year_from) if year_from else None
        high = int(year_to) if year_to else None
        if any(v is not None and not 1991 <= v <= 2200 for v in (low, high)) or low and high and low > high:
            raise ValueError("invalid_year_range")
        top = int(k or 20)
        if top not in (10, 20, 50, 100):
            raise ValueError("invalid_top_k")
        if view == "top":
            limit = top
            sort = "relevance"
        signature = hashlib.sha256(
            json.dumps([query, field, sort, view, top, terms, category, low, high]).encode()
        ).hexdigest()
        offset = 0
        if cursor:
            try:
                saved = json.loads(base64.urlsafe_b64decode(cursor))
                if (
                    saved["q"] != signature
                    or type(saved["offset"]) is not int
                    or not 0 <= saved["offset"] <= 10000000
                ):
                    raise ValueError()
                offset = saved["offset"]
            except (ValueError, KeyError, TypeError):
                raise ValueError("invalid_cursor") from None
        exact_id = None
        requested_version = None
        if query.strip():
            try:
                exact_id, requested_version = resolve(query)
            except ValueError:
                pass
        groups = (
            with_tex_spellings(parse(query, terms="exact" if terms == "exact" else "expand"), query)
            if query.strip() and not exact_id
            else []
        )
        match = fts_expression(groups, field=None if field == "all" else field) if groups else ""
        if query.strip() and not exact_id and not groups:
            raise ValueError("invalid_query")
        if categories:
            category_match = "(" + " OR ".join(
                'categories:("' + code.replace(".", " ").replace("-", " ") + '")'
                for code in categories
            ) + ")"
            match = "(" + match + ") AND " + category_match if match else category_match
        where = []
        values = []
        if match:
            where.append("metadata MATCH ?")
            values.append(match)
        if exact_id:
            where.append("arxiv_id=?")
            values.append(exact_id)
        if categories:
            category_where = []
            for code in categories:
                if code in ARCHIVES:
                    category_where.append(
                        "(instr(' '||lower(categories)||' ',' '||?||' ')>0"
                        " OR instr(' '||lower(categories),' '||?||'.')>0)"
                    )
                    values.extend((code, code))
                else:
                    category_where.append("instr(' '||lower(categories)||' ',' '||?||' ')>0")
                    values.append(code)
            where.append("(" + " OR ".join(category_where) + ")")
        def year_sql(column):
            return (
                "CASE WHEN instr("
                + column
                + ",'/')>0 THEN (CASE WHEN CAST(substr("
                + column
                + ",instr("
                + column
                + ",'/')+1,2) AS INTEGER)>=91 THEN 1900 ELSE 2000 END)+CAST(substr("
                + column
                + ",instr("
                + column
                + ",'/')+1,2) AS INTEGER) WHEN length("
                + column
                + ")>=9 THEN 2000+CAST(substr("
                + column
                + ",1,2) AS INTEGER) ELSE NULL END"
            )

        year = year_sql("arxiv_id")
        if low:
            where.append(year + ">=?")
            values.append(low)
        if high:
            where.append(year + "<=?")
            values.append(high)
        clause = " WHERE " + " AND ".join(where) if where else ""
        explanation = {"terms": "exact" if terms == "exact" else "expand", "groups": describe(groups)}
        if exact_id:
            explanation["number"] = exact_id + ("v" + str(requested_version) if requested_version else "")
        with closing(self.index_connection()) as db:
            if exact_id and db.execute("SELECT 1 FROM sqlite_master WHERE name='documents'").fetchone():
                clause = clause.replace("arxiv_id=?", "rowid=(SELECT id FROM documents WHERE arxiv_id=?)")
            if totals != "defer":
                if not clause:
                    total = db.execute("SELECT COUNT(*) FROM metadata_docsize").fetchone()[0]
                elif (
                    not match
                    and not exact_id
                    and not category
                    and db.execute("SELECT 1 FROM sqlite_master WHERE name='documents'").fetchone()
                ):
                    if low and low >= 2008:
                        modern_low = max(2008, low)
                        modern_high = min(2099, high or 2099)
                        if modern_low <= modern_high:
                            total = db.execute(
                                "SELECT COUNT(*) FROM documents d JOIN metadata_docsize s ON s.id=d.id "
                                "WHERE d.arxiv_id>=? AND d.arxiv_id<?",
                                (f"{modern_low - 2000:02d}01", f"{modern_high - 2000:02d}13"),
                            ).fetchone()[0]
                        else:
                            total = 0
                    else:
                        filters = []
                        args = []
                        if low:
                            filters.append(year_sql("d.arxiv_id") + ">=?")
                            args.append(low)
                        if high:
                            filters.append(year_sql("d.arxiv_id") + "<=?")
                            args.append(high)
                        total = db.execute(
                            "SELECT COUNT(*) FROM documents d JOIN metadata_docsize s ON s.id=d.id WHERE "
                            + " AND ".join(filters),
                            args,
                        ).fetchone()[0]
                elif categories and not exact_id and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='metadata_content'"
                ).fetchone():
                    # Read exact category strings from FTS's stored rows in one join.
                    # Virtual-column reads otherwise perform a content lookup per hit.
                    count_clause = clause.replace("lower(categories)", "lower(content.c4)").replace(
                        "arxiv_id", "content.c0"
                    )
                    total = db.execute(
                        "SELECT COUNT(*) FROM metadata JOIN metadata_content content "
                        "ON content.id=metadata.rowid" + count_clause, values
                    ).fetchone()[0]
                else:
                    total = db.execute("SELECT COUNT(*) FROM metadata" + clause, values).fetchone()[0]
            else:
                total = None
            rows = []
            if totals != "only":
                ordering = (
                    year + " DESC,arxiv_id DESC,rowid DESC"
                    if sort == "year"
                    else "rank,rowid"
                    if groups
                    else "rowid DESC"
                )
                has_documents = db.execute("SELECT 1 FROM sqlite_master WHERE name='documents'").fetchone()
                if not match and not exact_id and not category and has_documents:
                    filters = []
                    args = []
                    if low:
                        filters.append(year_sql("d.arxiv_id") + ">=?")
                        args.append(low)
                    if high:
                        filters.append(year_sql("d.arxiv_id") + "<=?")
                        args.append(high)
                    filt = " WHERE " + " AND ".join(filters) if filters else ""
                    if sort == "year":
                        modern_low = max(2007, low or 2007)
                        modern_high = min(2099, high or 2099)
                        modern = []
                        if modern_low <= modern_high:
                            modern = db.execute(
                                "SELECT d.id,d.arxiv_id,"
                                + year_sql("d.arxiv_id")
                                + " FROM documents d JOIN metadata_docsize s ON s.id=d.id WHERE d.arxiv_id>=? AND d.arxiv_id<? ORDER BY d.arxiv_id DESC LIMIT ? OFFSET ?",
                                (
                                    f"{modern_low - 2000:02d}01",
                                    f"{modern_high - 2000:02d}13",
                                    limit + 1,
                                    offset,
                                ),
                            ).fetchall()
                        chosen = list(modern)
                        if len(chosen) < limit + 1 and not (low and low >= 2008):
                            modern_count = 0
                            if modern_low <= modern_high:
                                modern_count = db.execute(
                                    "SELECT COUNT(*) FROM documents d JOIN metadata_docsize s ON s.id=d.id WHERE d.arxiv_id>=? AND d.arxiv_id<?",
                                    (f"{modern_low - 2000:02d}01", f"{modern_high - 2000:02d}13"),
                                ).fetchone()[0]
                            old_where = ["instr(d.arxiv_id,'/')>0", *filters]
                            chosen.extend(
                                db.execute(
                                    "SELECT d.id,d.arxiv_id,"
                                    + year_sql("d.arxiv_id")
                                    + " FROM documents d JOIN metadata_docsize s ON s.id=d.id WHERE "
                                    + " AND ".join(old_where)
                                    + " ORDER BY "
                                    + year_sql("d.arxiv_id")
                                    + " DESC,d.arxiv_id DESC LIMIT ? OFFSET ?",
                                    [*args, limit + 1 - len(chosen), max(0, offset - modern_count)],
                                ).fetchall()
                            )
                    else:
                        chosen = db.execute(
                            "SELECT d.id,d.arxiv_id,"
                            + year_sql("d.arxiv_id")
                            + " FROM documents d JOIN metadata_docsize s ON s.id=d.id"
                            + filt
                            + " ORDER BY d.id DESC LIMIT ? OFFSET ?",
                            [*args, limit + 1, offset],
                        ).fetchall()
                    if chosen:
                        data = db.execute(
                            "SELECT rowid,arxiv_id,title,authors,abstract,categories FROM metadata WHERE rowid IN ("
                            + ",".join("?" for _ in chosen)
                            + ")",
                            [c[0] for c in chosen],
                        ).fetchall()
                        by_id = {row[0]: row for row in data}
                        rows = [(*by_id[c[0]], c[2]) for c in chosen if c[0] in by_id]

                else:
                    rows = db.execute(
                        "SELECT rowid,arxiv_id,title,authors,abstract,categories,"
                        + year
                        + " FROM metadata"
                        + clause
                        + " ORDER BY "
                        + ordering
                        + " LIMIT ? OFFSET ?",
                        [*values, limit + 1, offset],
                    ).fetchall()
        items = []
        for position, row in enumerate(rows[:limit], offset + 1):
            item = dict(
                zip(("paper_id", "arxiv_id", "title", "authors_raw", "abstract", "categories", "year"), row)
            )
            item["categories"] = item["categories"].split()
            item["year_source"] = "arxiv_identifier" if item["year"] is not None else None
            item["requested_version"] = requested_version
            if view == "top":
                item["position"] = position
            items.append(item)
        return {
            "scope": "metadata",
            "items": items,
            "query": explanation,
            "total": total,
            "total_exact": True,
            "partial": False,
            "next_cursor": base64.urlsafe_b64encode(
                json.dumps({"q": signature, "offset": offset + limit}).encode()
            ).decode()
            if len(rows) > limit and view != "top"
            else None,
        }


def configured_catalog():
    from ..compat import env_get
    profile = env_get("SIFTRA_ARXIV_READER_CONFIG", "CIRDC_ARXIV_READER_CONFIG")
    return Catalog(profile) if profile else None


def routes(catalog=None, *, prefix="/api/arxiv"):
    catalog = catalog or configured_catalog()
    if catalog is None:
        return []

    async def endpoint(request):
        try:
            params = request.query_params
            paper_id = request.path_params.get("paper_id")
            if request.url.path.endswith("/overview"):
                return JSONResponse(await run_in_threadpool(catalog.overview))
            if request.url.path.endswith("/resolve"):
                identifier, version = resolve(params.get("id", ""))
                paper = await run_in_threadpool(catalog.paper, arxiv_id=identifier)
                value = {"paper": paper, "paper_version": version}
            elif paper_id:
                paper = await run_in_threadpool(catalog.paper, paper_id=paper_id)
                value = (
                    {"versions": paper["versions"]}
                    if paper and request.url.path.endswith("/versions")
                    else {"paper": paper}
                )
            else:
                options = {
                    key: params[key]
                    for key in (
                        "field",
                        "sort",
                        "view",
                        "k",
                        "terms",
                        "category",
                        "year_from",
                        "year_to",
                        "totals",
                    )
                    if key in params
                }
                value = await run_in_threadpool(
                    catalog.search,
                    params.get("q", ""),
                    int(params.get("limit", 20)),
                    params.get("cursor"),
                    **options,
                )
                include_dates = params.get("include_dates", "0")
                if include_dates not in ("0", "1"):
                    raise ValueError("invalid_date_option")
                if include_dates == "1":
                    value["items"] = await run_in_threadpool(catalog.with_submission_dates, value["items"])
                return JSONResponse(value)
            return JSONResponse(value, status_code=200 if paper else 404)
        except ValueError:
            return JSONResponse({"error": "invalid_arxiv_query"}, status_code=422)
        except (OSError, RuntimeError, sqlite3.Error, pymysql.MySQLError):
            return JSONResponse({"error": "arxiv_catalog_unavailable"}, status_code=503)

    base = prefix.rstrip("/")
    return [
        Route(base + "/papers", endpoint),
        Route(base + "/overview", endpoint),
        Route(base + "/resolve", endpoint),
        Route(base + "/papers/{paper_id:int}", endpoint),
        Route(base + "/papers/{paper_id:int}/versions", endpoint),
    ]

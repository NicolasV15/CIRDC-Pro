"""Deterministic reference links through explicitly read-only local indexes."""
import json
import re
import sqlite3
import unicodedata
from contextlib import ExitStack
from itertools import product
from pathlib import Path
from urllib.parse import urlencode

from .model import clean_text, normalize_doi

ARXIV = r'(?:\d{4}\.\d{4,5}|[a-z][a-z.-]+/\d{7})(?:v[1-9]\d*)?'
DOI = re.compile(r'10\.\d{4,9}/[^\s<>"，。；]+', re.IGNORECASE)
FTS_STOPWORDS = set('the and for with from into onto upon over under between through during before after above below about against among'.split())
FTS_LIMIT = 64


def normalized_title(value):
    return ''.join(ch for ch in unicodedata.normalize('NFKC', value or '').casefold() if ch.isalnum())


def first_surname(value):
    if isinstance(value, list):
        value = value[0] if value else ''
    if isinstance(value, dict):
        value = value.get('name') or value.get('preferredName') or value.get('family') or ''
    text = re.split(r';|；|\band\b', clean_text(value), maxsplit=1, flags=re.IGNORECASE)[0].strip()
    text = re.sub(r'(?:\bet\s+al\.?|等)[,，\s]*$', '', text, flags=re.IGNORECASE).strip()
    if re.match(r'^[\u4e00-\u9fff]', text):
        return text[:2] if text[:2] in ('欧阳', '司马', '上官', '诸葛', '夏侯', '皇甫', '尉迟', '公孙', '慕容', '司徒') else text[:1]
    text = re.split(r'[,，]', text, maxsplit=1)[0].strip()
    words = [word for word in text.split() if word.lower().rstrip('.') not in ('et', 'al')]
    if words:
        last = words[-1]
        initials = (re.fullmatch(r'[A-Za-z](?:[.-]{1,2}[A-Za-z])*\.?', last)
                    or len(last) == 1 or (len(last) <= 2 and last.isupper()))
        text = words[0] if initials else last
    return ''.join(ch for ch in unicodedata.normalize('NFKD', text).casefold() if ch.isalpha())


def _title_query(title):
    tokens = dict.fromkeys(re.findall(r'[^\W_]{2,}', unicodedata.normalize('NFKC', title).lower()))
    tokens = sorted((t for t in tokens if t not in FTS_STOPWORDS), key=len, reverse=True)[:5]
    return 'title : (' + ' AND '.join('"' + token + '"' for token in tokens) + ')' if tokens else None


def _doi_case_ranges(doi):
    # Bound the mixed-case check to prefixes that a binary index can seek.
    # For short suffixes the bounds reduce to a finite set of exact spellings.
    letters = list(re.finditer(r'[a-zA-Z]', doi))
    prefix = doi[:letters[5].start()] if len(letters) > 5 else doi
    parts = [(ch.lower(), ch.upper()) if re.fullmatch(r'[a-zA-Z]', ch) else (ch,) for ch in prefix]
    return prefix == doi, [''.join(chars) for chars in product(*parts)]


def _doi(value):
    match = DOI.search(value or '')
    if not match:
        return None
    candidate = match[0].rstrip('.,;:，。；]}')
    while candidate.endswith(')') and candidate.count(')') > candidate.count('('):
        candidate = candidate[:-1]
    return normalize_doi(candidate)


def normalize_reference(raw, ordinal):
    if isinstance(raw, str):
        raw = {'text': raw}
    if not isinstance(raw, dict):
        raise ValueError('invalid_reference_item')
    order = raw.get('order', ordinal)
    if type(order) is not int or not 1 <= order <= 1000000:
        raise ValueError('invalid_reference_order')
    text = clean_text(raw.get('text'))
    title = clean_text(raw.get('title')) or None
    doi = _doi(clean_text(raw.get('doi'))) or _doi(text)
    arxiv = clean_text(raw.get('arxiv_id'))
    match = re.fullmatch(r'(?:arxiv:\s*)?(' + ARXIV + ')', arxiv, re.IGNORECASE)
    if not match:
        match = re.search(r'(?:arxiv:\s*|arxiv\.org/(?:abs|html)/)(' + ARXIV + r')(?![A-Za-z0-9])', text, re.IGNORECASE)
    arxiv_id = re.sub(r'v[1-9]\d*$', '', match[1], flags=re.IGNORECASE).lower() if match else None
    key = clean_text(raw.get('cnki_key') or raw.get('kns_filename') or raw.get('cnki_id') or raw.get('C8'))
    if not key:
        match = re.search(r'(?:filename|APPINFOSIGN)\s*[=:]\s*([A-Za-z0-9._-]{4,80})', text, re.IGNORECASE)
        if not match:
            match = re.search(r'\b([A-Za-z0-9_-]{4,75}\.(?:nh|caj))\b', text, re.IGNORECASE)
        key = match[1] if match else ''
    elif '=' in key:
        match = re.search(r'(?:filename|APPINFOSIGN)\s*[=:]\s*([A-Za-z0-9._-]{4,80})', key, re.IGNORECASE)
        key = match[1] if match else key
    key = key.split(':')[-1].lower().rstrip('.,;，。；')
    if key and not re.fullmatch(r'[a-z0-9._-]{4,80}', key):
        raise ValueError('invalid_reference_cnki_key')
    year = raw.get('year')
    if year not in (None, ''):
        if isinstance(year, bool) or not re.fullmatch(r'(?:18|19|20|21)\d{2}|2200', str(year)):
            raise ValueError('invalid_reference_year')
        year = int(year)
    else:
        year = None
    authors = raw.get('authors') or raw.get('author') or []
    if isinstance(authors, str):
        authors = [part.strip() for part in re.split('[;；]', authors) if part.strip()]
    if not isinstance(authors, list) or any(not isinstance(a, (str, dict)) for a in authors):
        raise ValueError('invalid_reference_authors')
    if not any((text, title, doi, arxiv_id, key)):
        raise ValueError('empty_reference_item')
    return dict(order=order, label=clean_text(raw.get('label')) or f'[{order}]',
                text=text or title or doi or arxiv_id or key, title=title, authors=authors,
                year=year, doi=doi, arxiv_id=arxiv_id, cnki_key=key or None)


def _target(kind, identifier, method):
    identifier = str(identifier)
    if not re.fullmatch(r'[0-9]{1,64}', identifier):
        raise ValueError('invalid_reference_index_identifier')
    prefix = {'ieee': '/papers/', 'arxiv': '/arxiv/papers/', 'cnki': '/cnki/papers/'}[kind]
    return dict(target_kind=kind + '_paper', target_id=identifier, target_number=identifier,
                target_url=prefix + identifier, match_method=method)


class ReferenceLinker:
    """An omitted optional index is absent; a broken configured index fails."""

    def __init__(self, config):
        self.stack = ExitStack()
        self.sources = {}
        options = config.get('reference_indexes', {})
        if not isinstance(options, dict) or set(options) - {'ieee', 'arxiv', 'cnki'}:
            raise ValueError('invalid_reference_indexes')
        try:
            for kind in ('ieee', 'cnki', 'arxiv'):
                path = options[kind] if kind in options else (config.get('index_path') if kind == 'cnki' else None)
                if path is None and kind not in options:
                    continue
                if not isinstance(path, (str, Path)) or not str(path):
                    raise ValueError('invalid_reference_index_path')
                path = Path(path).expanduser().resolve()
                if not path.is_file():
                    raise ValueError('reference_index_unavailable:' + kind)
                db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=10)
                self.stack.callback(db.close)
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA query_only=ON')
                if kind == 'cnki' and config.get('database_id'):
                    identities = db.execute('SELECT database_id FROM identity').fetchall()
                    if len(identities) != 1 or identities[0][0] != config['database_id']:
                        raise ValueError('reference_index_identity_mismatch:cnki')
                db.create_function('cnki_norm_title', 1, normalized_title, deterministic=True)
                source = self._describe(kind, db)
                self.sources[kind] = source
        except BaseException:
            self.stack.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stack.close()

    @staticmethod
    def _describe(kind, db):
        table = 'docs' if kind == 'ieee' else 'documents'
        columns = {row['name'] for row in db.execute(f'PRAGMA table_info({table})')}
        identifier = 'number' if kind == 'ieee' else 'id'
        if identifier not in columns or (kind == 'arxiv' and 'arxiv_id' not in columns):
            raise ValueError('incompatible_reference_index:' + kind)
        if kind == 'ieee' and not {'number', 'doi', 'title', 'authors', 'year'}.issubset(columns):
            raise ValueError('incompatible_reference_index:' + kind)
        metadata = {row['name'] for row in db.execute('PRAGMA table_info(metadata)')} if kind == 'arxiv' else set()
        joined = {'title', 'authors', 'arxiv_id'}.issubset(metadata)
        base = f'{table} d' + (' LEFT JOIN metadata m ON m.rowid=d.id' if joined else '')

        def expression(field, alternatives=()):
            for name in (field, *alternatives):
                if name in columns:
                    return 'd.' + name
            if joined and field in metadata:
                return 'm.' + field
            if 'document' in columns:
                return f"json_extract(d.document,'$.{field}')"
            return 'NULL'

        year = expression('year', ('degree_year',))
        if kind == 'arxiv' and year == 'NULL':
            year = ("CASE WHEN instr(d.arxiv_id,'/')=0 THEN 2000+CAST(substr(d.arxiv_id,1,2) AS INTEGER) "
                    "ELSE 1900+CAST(substr(d.arxiv_id,instr(d.arxiv_id,'/')+1,2) AS INTEGER) END")
        elif kind == 'arxiv' and year.startswith('json_extract'):
            year = ("COALESCE(" + year + ",CAST(substr(json_extract(d.document,'$.published'),1,4) AS INTEGER),"
                    "CASE WHEN instr(d.arxiv_id,'/')=0 THEN 2000+CAST(substr(d.arxiv_id,1,2) AS INTEGER) "
                    "ELSE 1900+CAST(substr(d.arxiv_id,instr(d.arxiv_id,'/')+1,2) AS INTEGER) END)")
        expr = dict(doi=expression('doi'), title=expression('title'), authors=expression('authors', ('author', 'authors_raw')),
                    year=year, kns_filename=expression('kns_filename', ('filename',)))
        if kind == 'arxiv':
            expr['arxiv_id'] = 'd.arxiv_id'
        if expr['title'] == 'NULL' or (kind == 'cnki' and expr['kns_filename'] == 'NULL'):
            raise ValueError('incompatible_reference_index:' + kind)
        projection = ','.join(value + ' AS ' + key for key, value in expr.items())
        sql = f'SELECT DISTINCT d.{identifier} AS target_id,' + projection + ' FROM ' + base
        condition = 'd.deleted=0' if 'deleted' in columns else '1=1'
        fts_name = 'metadata' if kind == 'arxiv' else 'search'
        fts = db.execute('SELECT sql FROM sqlite_master WHERE type=\'table\' AND name=?', (fts_name,)).fetchone()
        fts_table = fts_name if fts and re.search(r'\bUSING\s+fts5\s*\(', fts[0], re.IGNORECASE) else None
        doi_indexed = expr['doi'] == 'd.doi' and any(
            first['name'] == 'doi' and first['coll'] == 'BINARY'
            for entry in db.execute(f'PRAGMA index_list({table})') if not entry['partial']
            for first in db.execute('SELECT name,coll FROM pragma_index_xinfo(?) WHERE seqno=0', (entry['name'],))
        )
        has_paper_aliases = (
            kind == 'cnki'
            and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_aliases'").fetchone() is not None
        )
        return dict(db=db, sql=sql, condition=condition, expr=expr, fts_table=fts_table,
                    doi_indexed=doi_indexed, has_paper_aliases=has_paper_aliases)

    @staticmethod
    def _rows(source, where, params):
        return source['db'].execute(source['sql'] + ' WHERE ' + source['condition'] + ' AND ' + where, params).fetchall()

    def _doi_rows(self, source, doi):
        expr = source['expr']['doi']
        if expr == 'NULL':
            return []
        if not source['doi_indexed']:
            return self._rows(source, 'lower(' + expr + ')=?', (doi,))
        canonical = (doi.lower(), doi.upper())
        rows = self._rows(source, f'({expr}=? OR {expr}=?)', canonical)
        if len(rows) > 1:
            return rows
        exact, variants = _doi_case_ranges(doi)
        if exact:
            variants = [value for value in variants if value not in canonical]
            if variants:
                placeholders = ','.join('?' for _ in variants)
                rows += self._rows(source, f'{expr} IN ({placeholders})', variants)
            return rows
        ranges = ' OR '.join(f'({expr}>=? AND {expr}<?)' for _ in variants)
        # The exclusive upper bound includes this prefix and every suffix.
        bounds = [value for prefix in variants for value in (prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1))]
        return rows + self._rows(source, f'({ranges}) AND lower({expr})=? AND {expr} NOT IN (?,?)',
                                 (*bounds, doi, *canonical))

    def _title_rows(self, source, title, year):
        where = 'cnki_norm_title(' + source['expr']['title'] + ')=? AND ' + source['expr']['year'] + ' BETWEEN ? AND ?'
        params = (normalized_title(title), year - 1, year + 1)
        table = source['fts_table']
        if not table:
            return self._rows(source, where, params), False
        query = _title_query(title)
        if not query:
            return [], False
        ids = [row[0] for row in source['db'].execute(
            f'SELECT rowid FROM {table} WHERE {table} MATCH ? LIMIT {FTS_LIMIT}', (query,))]
        if not ids:
            return [], False
        where += ' AND d.id IN (' + ','.join('?' for _ in ids) + ')'
        return self._rows(source, where, (*params, *ids)), len(ids) == FTS_LIMIT

    def link(self, item):
        doi = item.get('doi')
        if doi:
            for kind in ('ieee', 'cnki', 'arxiv'):
                if kind not in self.sources:
                    continue
                source = self.sources[kind]
                rows = self._doi_rows(source, doi)
                if len(rows) == 1:
                    return {**item, **_target(kind, rows[0]['target_id'], 'doi')}
                if len(rows) > 1:
                    return self._scholar(item, 'ambiguous_doi')
        if item.get('arxiv_id') and 'arxiv' in self.sources:
            source = self.sources['arxiv']
            rows = self._rows(source, 'd.arxiv_id=?', (item['arxiv_id'],))
            if len(rows) == 1:
                return {**item, **_target('arxiv', rows[0]['target_id'], 'arxiv_id')}
            if len(rows) > 1:
                return self._scholar(item, 'ambiguous_arxiv_id')
        if item.get('cnki_key') and 'cnki' in self.sources:
            source = self.sources['cnki']
            key = item['cnki_key']
            where = 'lower(' + source['expr']['kns_filename'] + ')=?'
            params = [key]
            if source['has_paper_aliases']:
                where = '(' + where + " OR d.id IN (SELECT paper_id FROM paper_aliases WHERE alias_kind IN ('kns_filename','doi_slug') AND alias_value=?))"
                params.append(key)
            rows = self._rows(source, where, params)
            if len(rows) == 1:
                return {**item, **_target('cnki', rows[0]['target_id'], 'cnki_filename')}
            if len(rows) > 1:
                return self._scholar(item, 'ambiguous_cnki_filename')
        title = item.get('title') or ''
        han = len(re.findall(r'[\u4e00-\u9fff]', title))
        latin = len(re.findall(r'[a-z0-9]', normalized_title(title)))
        surname = first_surname(item.get('authors'))
        if (han >= 10 or latin >= 24) and item.get('year') and surname:
            matches = []
            for kind, source in self.sources.items():
                rows, saturated = self._title_rows(source, title, item['year'])
                if saturated:
                    return self._scholar(item, 'unmatched')
                for row in rows:
                    authors = row['authors']
                    if isinstance(authors, str) and authors.startswith('['):
                        try:
                            authors = json.loads(authors)
                        except ValueError:
                            pass
                    if first_surname(authors) == surname:
                        matches.append((kind, row['target_id']))
            if len(matches) == 1:
                return {**item, **_target(*matches[0], 'title_year_author')}
        return self._scholar(item, 'unmatched')

    @staticmethod
    def _scholar(item, reason):
        query = item.get('doi') or item.get('title') or item['text']
        return {**item, 'target_kind': 'scholar', 'target_id': None, 'target_number': None,
                'target_url': 'https://scholar.google.com/scholar?' + urlencode({'q': query[:2000]}),
                'match_method': reason}

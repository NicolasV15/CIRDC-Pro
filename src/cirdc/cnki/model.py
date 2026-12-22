"""Normalization and source-preserving merge for CNKI master's and doctoral theses."""
import hashlib
import json
import re
from urllib.parse import parse_qs, urlsplit

from . import NORMALIZER_VERSION
from .native_attrs import (
    FUND_LEVELS,
    METRIC_FIELDS,
    build_advisor_ranks,
    extract_native_flags,
    normalize_date,
    parse_file_size_kb,
    parse_float_metric,
    parse_funds,
    parse_int_metric,
    parse_pages_and_count,
    source_database_label_for,
)
from .quality import classify_abstract_state

CNKI_HOSTS = {
    'kns.cnki.net',
    'link.cnki.net',
    'chn.oversea.cnki.net',
    'oversea.cnki.net',
    'wap.cnki.net',
    'www.cnki.net',
    'cdmd.cnki.com.cn',
}
FILENAME_RE = re.compile(r'^[A-Za-z0-9._-]{4,80}$')
CNKI_ID_RE = re.compile(r'^(CDFD|CMFD|CDMD|CJFD|CPFD|CNKI):[A-Za-z0-9._-]{4,80}$')
DOI_RE = re.compile(r'^(?:doi\s*[:：]?\s*|(?:https?://)?(?:dx\.)?doi\.org/)?(10\.\d{4,9}/\S+)$', re.I)
YEAR_RE = re.compile(r'\b(19[5-9]\d|20\d\d|21\d\d)\b')

DEGREE_MAP = {
    'doctoral': 'doctoral',
    'doctor': 'doctoral',
    'phd': 'doctoral',
    'ph.d': 'doctoral',
    'ph.d.': 'doctoral',
    '博士': 'doctoral',
    '博士论文': 'doctoral',
    '博士学位论文': 'doctoral',
    'cdfd': 'doctoral',
    'master': 'master',
    'masters': 'master',
    'ms': 'master',
    'm.s.': 'master',
    '硕士': 'master',
    '硕士论文': 'master',
    '硕士学位论文': 'master',
    'cmfd': 'master',
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def checksum(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def clean_text(value):
    if value is None:
        return ''
    text = re.sub(r'[\r\n\t]+', ' ', str(value))
    return re.sub(r'\s{2,}', ' ', text).strip()


def split_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        items = [clean_text(v) for v in value]
    else:
        items = [clean_text(part) for part in re.split(r'[;；,，/|\n]+', str(value))]
    seen = []
    for item in items:
        if item and item not in seen:
            seen.append(item)
    return seen


def normalize_doi(value):
    text = clean_text(value)
    if not text:
        return None
    match = DOI_RE.match(text)
    if not match:
        return None
    return match.group(1).rstrip('.,;:"\'').lower()


def normalize_year(value):
    if value is None or value == '':
        return None
    if isinstance(value, int):
        return value if 1950 <= value <= 2200 else None
    match = YEAR_RE.search(str(value))
    if not match:
        return None
    year = int(match.group(1))
    return year if 1950 <= year <= 2200 else None


def normalize_degree(value, db_code=''):
    for candidate in (value, db_code):
        text = clean_text(candidate).lower()
        if not text:
            continue
        if text in DEGREE_MAP:
            return DEGREE_MAP[text]
        if '博士' in text or 'doctor' in text or 'phd' in text or 'cdfd' in text:
            return 'doctoral'
        if '硕士' in text or 'master' in text or 'cmfd' in text:
            return 'master'
    return 'unknown'


def normalize_db_code(value, degree='unknown'):
    text = clean_text(value).upper()
    if text in ('CDFD', 'CMFD', 'CDMD', 'CJFD', 'CPFD'):
        return text
    if 'CDFD' in text or degree == 'doctoral':
        return 'CDFD'
    if 'CMFD' in text or degree == 'master':
        return 'CMFD'
    return 'CDMD'


def parse_cnki_url(url):
    """Validate and extract (safe_url, db_code, filename) from a CNKI link."""
    text = clean_text(url)
    if not text:
        return None, None, None
    parsed = urlsplit(text)
    if parsed.scheme not in ('http', 'https') or (parsed.hostname or '').lower() not in CNKI_HOSTS:
        return None, None, None
    qs = {k.lower(): v[0] for k, v in parse_qs(parsed.query).items() if v}
    db_code = clean_text(qs.get('dbcode') or qs.get('dbname') or '').upper()[:4]
    if db_code not in ('CDFD', 'CMFD', 'CDMD', 'CJFD', 'CPFD'):
        db_code = None
    filename = clean_text(qs.get('filename') or '')
    if not filename:
        match = re.search(r'/(CDFD|CMFD)-([A-Za-z0-9._-]+?)\.htm', parsed.path, re.I)
        if match:
            db_code = db_code or match.group(1).upper()
            filename = match.group(2)
        else:
            doi_match = re.search(r'/doi/10\.\d{4,9}/(d\.cnki\.[A-Za-z0-9._-]+)', parsed.path, re.I)
            if doi_match:
                filename = doi_match.group(1).lower()
    if filename and not FILENAME_RE.fullmatch(filename):
        filename = None
    safe_url = 'https://' + parsed.hostname.lower() + parsed.path + (('?' + parsed.query) if parsed.query else '')
    return safe_url[:512], db_code, filename or None


def resolve_identifier(value):
    """Resolve a CNKI identifier, filename, or official CNKI URL to a canonical lookup tuple."""
    text = clean_text(value)
    if not text:
        raise ValueError('invalid_cnki_identifier')
    if '://' in text:
        safe_url, db_code, filename = parse_cnki_url(text)
        if not safe_url or not filename:
            raise ValueError('invalid_cnki_identifier')
        return (f'{db_code or "CDMD"}:{filename}', filename)
    upper = text.upper()
    if CNKI_ID_RE.fullmatch(text):
        prefix, _, rest = text.partition(':')
        return (prefix.upper() + ':' + rest, rest if prefix.upper() != 'CNKI' else None)
    if upper.startswith(('CDFD:', 'CMFD:', 'CDMD:', 'CJFD:', 'CPFD:', 'CNKI:')):
        prefix, _, rest = text.partition(':')
        if not FILENAME_RE.fullmatch(rest):
            raise ValueError('invalid_cnki_identifier')
        return (prefix.upper() + ':' + rest, rest if prefix.upper() != 'CNKI' else None)
    if FILENAME_RE.fullmatch(text):
        return (None, text)
    raise ValueError('invalid_cnki_identifier')


def _fallback_cnki_id(title, author, institution, year, degree):
    basis = '|'.join([
        clean_text(title).lower(),
        clean_text(author).lower(),
        clean_text(institution).lower(),
        str(year or ''),
        degree,
    ])
    return 'CNKI:' + hashlib.sha256(basis.encode('utf-8')).hexdigest()[:20]


def normalize(raw, *, source, raw_ref, raw_hash, trust_abstract_state=False):
    """Validate and normalize one dissertation metadata record."""
    if not isinstance(raw, dict):
        raise TypeError('Dissertation record must be an object')
    title = clean_text(raw.get('title'))
    title_en = clean_text(raw.get('title_en')) or None
    if not title and not title_en:
        raise ValueError('Dissertation title is required')
    if not title:
        title = title_en
    author = clean_text(raw.get('author')) or None
    advisors = split_list(raw.get('advisors') or raw.get('advisor'))
    institution = clean_text(raw.get('institution')) or None
    major = clean_text(raw.get('major')) or None
    degree_year = normalize_year(raw.get('degree_year') or raw.get('year'))
    clc_codes = [code.upper() for code in split_list(raw.get('clc_codes') or raw.get('clc'))]
    keywords = split_list(raw.get('keywords'))
    keywords_en = split_list(raw.get('keywords_en'))
    abstract = clean_text(raw.get('abstract')) or None
    abstract_en = clean_text(raw.get('abstract_en')) or None
    doi = normalize_doi(raw.get('doi'))
    if not doi:
        link = clean_text(raw.get('cnki_url') or raw.get('url'))
        match = re.search(r'/doi/(10\.\d{4,9}/[^?#]+)', link, re.I)
        doi = normalize_doi(match.group(1)) if match else None
    safe_url, url_db_code, url_filename = parse_cnki_url(raw.get('cnki_url') or raw.get('url'))
    raw_filename = clean_text(raw.get('kns_filename') or raw.get('filename'))
    doi_suffix = None
    if doi:
        dm = re.search(r'/(d\.cnki\.[A-Za-z0-9._-]+)$', doi, re.I)
        if dm and FILENAME_RE.fullmatch(dm.group(1)):
            doi_suffix = dm.group(1).lower()
    filename = raw_filename if raw_filename and FILENAME_RE.fullmatch(raw_filename) else (url_filename or doi_suffix)
    kns_filename = filename.lower() if filename and not filename.lower().startswith('d.cnki.') else None
    filename = kns_filename or doi_suffix or filename
    if not doi_suffix and filename and re.fullmatch(r'd\.cnki\.[a-z0-9]+\.\d{4}\.[a-z0-9]+', filename, re.I):
        doi_suffix = filename.lower()
    unit_match = re.search(r'd\.cnki\.([a-z0-9]+)\.(\d{4})\.([a-z0-9]+)$', doi or doi_suffix or '', re.I)
    unit_code = unit_match.group(1).lower() if unit_match else None
    raw_degree = clean_text(raw.get('degree'))
    degree_type = clean_text(raw.get('degree_type')) or None
    if not degree_type and raw_degree.lower() not in DEGREE_MAP and normalize_degree(raw_degree) != 'unknown':
        degree_type = raw_degree
    explicit_id = clean_text(raw.get('cnki_id') or raw.get('id'))
    id_code = explicit_id.partition(':')[0] if CNKI_ID_RE.fullmatch(explicit_id) else None
    raw_code = raw.get('db_code') or url_db_code or id_code or ''
    source_db = clean_text(raw.get('source_database')) or 'CNKI'
    degree = normalize_degree(raw_degree or degree_type, raw_code or source_db)
    db_code = normalize_db_code(raw_code, degree=degree)
    if db_code == 'CDMD' and degree in ('doctoral', 'master'):
        db_code = 'CDFD' if degree == 'doctoral' else 'CMFD'
    if degree == 'unknown' and db_code in ('CDFD', 'CMFD'):
        degree = normalize_degree(db_code)

    if explicit_id and CNKI_ID_RE.fullmatch(explicit_id):
        prefix, _, rest = explicit_id.partition(':')
        cnki_id = prefix.upper() + ':' + rest
        if not filename and prefix.upper() in ('CDFD', 'CMFD', 'CDMD', 'CJFD', 'CPFD'):
            filename = rest
    elif filename:
        cnki_id = f'{db_code}:{filename}'
    else:
        cnki_id = _fallback_cnki_id(title, author, institution, degree_year, degree)

    if not doi_suffix and filename and re.fullmatch(r'd\.cnki\.[a-z0-9]+\.\d{4}\.[a-z0-9]+', filename, re.I):
        doi_suffix = filename.lower()
        unit_code = doi_suffix.split('.')[2]
    if not unit_code:
        supplied_unit = clean_text(raw.get('unit_code'))
        if re.fullmatch(r'[A-Za-z0-9._-]{1,64}', supplied_unit) and supplied_unit not in ('.', '..'):
            unit_code = supplied_unit.lower()
    if not kns_filename and filename and not filename.lower().startswith('d.cnki.'):
        kns_filename = filename.lower()
    fingerprint = hashlib.sha256('|'.join([
        clean_text(title).lower(), clean_text(author).lower(), clean_text(institution).lower(),
        str(degree_year or ''), degree,
    ]).encode('utf-8')).hexdigest()
    abstract_state = classify_abstract_state(abstract)
    if abstract and raw.get('abstract_state') == 'complete' and (trust_abstract_state or source in ('enrich', 'fulltext_extract', 'detail')):
        abstract_state = 'complete'
    fund, funds, fund_level = parse_funds(raw.get('fund'), raw.get('funds'))
    pages, page_count = parse_pages_and_count(raw.get('pages'), raw.get('page_count'))
    file_size = raw.get('file_size_kb')
    if file_size is None or file_size == '':
        file_size = raw.get('file_size')
    document = {
        'cnki_id': cnki_id,
        'db_code': db_code,
        'filename': filename,
        'kns_filename': kns_filename,
        'unit_code': unit_code,
        'doi_slug': doi_suffix,
        'dedup_fingerprint': fingerprint,
        'issue_code': clean_text(raw.get('issue_code')) or None,
        'abstract_state': abstract_state,
        'keywords_state': 'complete' if keywords or keywords_en else 'pending',
        'degree': degree,
        'title': title,
        'title_en': title_en,
        'author': author,
        'advisors': advisors,
        'institution': institution,
        'major': major,
        'degree_year': degree_year,
        'clc_codes': clc_codes,
        'keywords': keywords,
        'keywords_en': keywords_en,
        'abstract': abstract,
        'abstract_en': abstract_en,
        'doi': doi,
        'cnki_url': safe_url,
        'quote_count': parse_int_metric(raw.get('quote_count')),
        'download_count': parse_int_metric(raw.get('download_count')),
        'pcsi': parse_float_metric(raw.get('pcsi')),
        'native_flags': extract_native_flags(raw),
        'fund': fund,
        'funds': funds,
        'fund_level': fund_level,
        'album': clean_text(raw.get('album')) or None,
        'special_topic': clean_text(raw.get('special_topic')) or None,
        'sub_topic': clean_text(raw.get('sub_topic')) or None,
        'degree_type': degree_type,
        'advisor_ranks': build_advisor_ranks(advisors, raw.get('advisor_ranks')),
        'publish_date': normalize_date(raw.get('publish_date')),
        'defense_date': normalize_date(raw.get('defense_date')),
        'pages': pages,
        'page_count': page_count,
        'file_size_kb': parse_file_size_kb(file_size),
        'issn_or_cn': clean_text(raw.get('issn_or_cn')) or None,
        'source_database_label': source_database_label_for(db_code, source_db, degree),
        'language': clean_text(raw.get('language')) or ('zh' if re.search(r'[\u4e00-\u9fff]', title) else 'en'),
        'source_database': source_db,
        'metadata_source': source,
        'enriched_sources': split_list(raw.get('enriched_sources')),
        'raw_ref': raw_ref,
        'raw_hash': raw_hash,
    }
    return {
        'cnki_id': cnki_id,
        'db_code': db_code,
        'filename': filename,
        'kns_filename': kns_filename,
        'unit_code': unit_code,
        'doi_slug': doi_suffix,
        'dedup_fingerprint': fingerprint,
        'issue_code': clean_text(raw.get('issue_code')) or None,
        'abstract_state': abstract_state,
        'keywords_state': 'complete' if keywords or keywords_en else 'pending',
        'degree': degree,
        'title': title,
        'title_en': title_en,
        'author': author,
        'advisors': '; '.join(advisors) or None,
        'institution': institution,
        'major': major,
        'degree_year': degree_year,
        'clc_codes': '; '.join(clc_codes) or None,
        'keywords': '; '.join(keywords + [k for k in keywords_en if k not in keywords]) or None,
        'abstract': abstract,
        'abstract_en': abstract_en,
        'doi': doi,
        'cnki_url': safe_url,
        'source': source,
        'raw_ref': raw_ref,
        'raw_hash': raw_hash,
        'normalizer': NORMALIZER_VERSION,
        'deleted': False,
        'document': document,
    }


def merge_document(old, incoming):
    """Preserve richer existing fields when a newer partial export omits them."""
    doc = dict(incoming['document'])
    if not old:
        return doc
    previous = old['document'] if isinstance(old['document'], dict) else json.loads(old['document'])
    doc['cnki_id'] = previous['cnki_id']
    old_state = previous.get('abstract_state') or classify_abstract_state(previous.get('abstract'))
    new_state = doc.get('abstract_state') or classify_abstract_state(doc.get('abstract'))
    if old_state == 'complete' and new_state != 'complete':
        doc['abstract'] = previous.get('abstract')
        doc['abstract_state'] = 'complete'
    if previous.get('db_code') in ('CDFD', 'CMFD') and doc.get('db_code') == 'CDMD':
        doc['db_code'] = previous['db_code']
    if previous.get('degree') in ('doctoral', 'master') and doc.get('degree') == 'unknown':
        doc['degree'] = previous['degree']
    for key, prev_value in previous.items():
        if key in ('metadata_source', 'raw_ref', 'raw_hash'):
            continue
        cur = doc.get(key)
        if cur is None or cur == '' or cur == [] or cur == 'unknown':
            if prev_value not in (None, '', [], 'unknown'):
                doc[key] = prev_value
        elif isinstance(cur, list) and isinstance(prev_value, list):
            merged = list(cur)
            for item in prev_value:
                if item not in merged:
                    merged.append(item)
            doc[key] = merged
    if not incoming['document'].get('abstract'):
        doc['abstract_state'] = old_state if doc.get('abstract') else 'pending'
    if (classify_abstract_state(previous.get('abstract_en')) == 'complete' and
            classify_abstract_state(doc.get('abstract_en')) != 'complete'):
        doc['abstract_en'] = previous['abstract_en']
    doc['keywords_state'] = 'complete' if doc.get('keywords') or doc.get('keywords_en') else 'pending'
    _merge_native(doc, previous, incoming['document'])
    return doc


def _merge_native(doc, previous, incoming):
    for key in METRIC_FIELDS:
        parse = parse_float_metric if key == 'pcsi' else parse_int_metric
        numbers = (parse(previous.get(key)), parse(incoming.get(key)))
        doc[key] = max((number for number in numbers if number is not None), default=None)
    doc['native_flags'] = extract_native_flags({
        'native_flags': extract_native_flags(previous) + extract_native_flags(incoming),
    })
    raw_funds = [item.get('fund') for item in (previous, incoming) if item.get('fund')]
    raw_funds = list(dict.fromkeys(raw_funds))
    combined = raw_funds[0] if len(raw_funds) == 1 else '; '.join(dict.fromkeys(
        part.strip() for value in raw_funds for part in re.split(r'[;；\n]+', value) if part.strip()))
    fund, funds, level = parse_funds(combined, doc.get('funds'))
    doc.update(fund=fund, funds=funds, fund_level=max(
        (value for value in (level, previous.get('fund_level'), incoming.get('fund_level')) if value in FUND_LEVELS),
        key=FUND_LEVELS.index, default=None))
    doc['source_database_label'] = source_database_label_for(doc.get('db_code'), doc.get('source_database'), doc.get('degree'))
    advisors = split_list(doc.get('advisors'))
    for source in (incoming, previous):
        ranks = source.get('advisor_ranks')
        if ranks and build_advisor_ranks(advisors, ranks) is ranks:
            doc['advisor_ranks'] = ranks
            break
    else:
        doc['advisor_ranks'] = build_advisor_ranks(advisors)


def aliases(doc):
    """Ordered strong identifiers, followed by the deterministic fallback."""
    result = []
    for kind in ('kns_filename', 'doi', 'doi_slug', 'cnki_id', 'dedup_fingerprint'):
        if doc.get(kind):
            result.append((kind, str(doc[kind]).lower() if kind != 'cnki_id' else doc[kind]))
    for field in ('kns_filename', 'doi_slug'):
        if doc.get(field):
            key = ('cnki_id', f'{doc["db_code"]}:{doc[field]}')
            if key not in result:
                result.append(key)
    return result


def compatible_identity(old, incoming):
    """A fingerprint cannot join conflicting strong identities or known degrees."""
    for key in ('kns_filename', 'doi'):
        if old.get(key) and incoming.get(key) and old[key] != incoming[key]:
            return False
    for key, unknown in (('degree', 'unknown'), ('db_code', 'CDMD')):
        if old.get(key) not in (None, unknown) and incoming.get(key) not in (None, unknown):
            if old[key] != incoming[key]:
                return False
    return True


class PaperIdentityError(ValueError):
    def __init__(self, code, *, paper_ids=()):
        super().__init__(code)
        self.code = code
        self.paper_ids = tuple(sorted(set(paper_ids)))


def thesis_identity_key(doc):
    """Require the full bibliographic tuple before comparing title variants."""
    author, institution, year, degree = (doc.get(key) for key in
                                         ('author', 'institution', 'degree_year', 'degree'))
    if author and institution and year and degree in ('master', 'doctoral'):
        return author, institution, year, degree
    return None


def connector_title_variant(old, incoming):
    """Flag a narrow title variant for review when one identity is provisional."""
    key = thesis_identity_key(incoming)
    advisors = set(split_list(incoming.get('advisors')))
    if not key or thesis_identity_key(old) != key or not advisors or advisors != set(split_list(old.get('advisors'))):
        return False
    if not compatible_identity(old, incoming):
        return False
    provisional = [doc.get('cnki_id', '').startswith('CNKI:')
                   and not any(doc.get(field) for field in ('kns_filename', 'doi', 'doi_slug'))
                   for doc in (old, incoming)]
    if provisional[0] == provisional[1]:
        return False
    left, right = (clean_text(doc.get('title')) for doc in (old, incoming))
    if len(left) != len(right):
        return False
    differences = [(a, b) for a, b in zip(left, right) if a != b]
    return differences in ([('与', '及')], [('及', '与')])

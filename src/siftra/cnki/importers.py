"""Multi-format parsers for CNKI master's and doctoral dissertation exports.

Supports RefWorks (.txt), EndNote (.enw), NoteFirst (.xml), RIS (.ris), Excel, CSV/TSV, and JSONL.
XML parsing disables DTD/external entities and network access.
"""
import csv
import hashlib
import io
import json
import re
from pathlib import Path

from lxml import etree

from .native_attrs import (
    FLAG_FIELDS,
    OLE_MAGIC,
    ZIP_MAGIC,
    decode_tabular,
    detect_tabular_variant,
    extract_native_flags,
    honor_value_enabled,
    is_markup_table,
    normalize_date,
    parse_biff_xls_rows,
    parse_html_table_rows,
    parse_xlsx_rows,
    parse_xml,
)

SUPPORTED_FORMATS = ('auto', 'refworks', 'endnote', 'notefirst', 'ris', 'csv', 'xls', 'xlsx', 'jsonl')

CSV_ALIASES = {
    'cnki_id': ('cnki_id', 'id', '编号', '唯一标识'),
    'db_code': ('db_code', 'dbcode', '库代码', '数据库代码', 'srcdatabase'),
    'issue_code': ('issue_code', 'issue', '期号'),
    'kns_filename': ('kns_filename',),
    'filename': ('filename', 'file_name', '文件名', '文献标识'),
    'degree': ('degree', 'degree_level', '学位', '学位级别', '文献类型', 'type'),
    'title': ('title', '题名', '标题', '篇名', '中文题名', '论文题目'),
    'title_en': ('title_en', 'english_title', '英文题名', '英文标题'),
    'author': ('author', 'authors', '作者', '学位论文作者'),
    'advisors': ('advisors', 'advisor', '导师', '指导教师', '第一导师'),
    'institution': ('institution', 'school', 'university', '学位授予单位', '授予单位', '单位', '来源', '机构'),
    'unit_code': ('unit_code', '单位代码'),
    'major': ('major', 'discipline', '专业', '学科专业', '学科'),
    'degree_year': ('degree_year', 'year', '年份', '学位年度', '年度', '出版年', '发表时间'),
    'clc_codes': ('clc_codes', 'clc', '分类号', '中图分类号'),
    'keywords': ('keywords', 'keyword', '关键词', '中文关键词'),
    'keywords_en': ('keywords_en', '英文关键词'),
    'abstract': ('abstract', '摘要', '中文摘要'),
    'abstract_en': ('abstract_en', '英文摘要'),
    'doi': ('doi', 'DOI'),
    'cnki_url': ('cnki_url', 'url', 'link', '链接', '网址', '原文链接'),
    'quote_count': ('quote_count', 'quote', 'cited', 'citation_count', 'citations', '被引', '被引频次', '被引次数', '引用次数'),
    'download_count': ('download_count', 'download', 'downloads', '下载', '下载频次', '下载次数'),
    'pcsi': ('pcsi', '综合指数', 'pcsi指数'),
    'native_flags': ('native_flags', 'flags', 'honors', 'honor', 'tags', '标识', '荣誉', '特色标识', '论文标识', '备注', 'note'),
    'fund': ('fund', 'funds', '基金', '资助基金', '基金资助', '基金项目'),
    'album': ('album', '专辑', '专辑名称'),
    'special_topic': ('special_topic', 'topic', '专题', '专题名称'),
    'sub_topic': ('sub_topic', '专题子栏目', '子栏目'),
    'degree_type': ('degree_type', '学位名称', '专业学位', '学位类别'),
    'publish_date': ('publish_date', 'pub_date', '公开日期', '网络出版日期', '出版日期', '发表日期', '上网日期'),
    'defense_date': ('defense_date', '答辩日期', '学位授予日期', '授予日期'),
    'pages': ('pages', '页数', '页码'),
    'page_count': ('page_count', '总页数'),
    'file_size_kb': ('file_size_kb', 'file_size', 'filesize', 'size', '大小', '文件大小'),
    'issn_or_cn': ('issn_or_cn', 'issn', 'cn', '标准刊号', '国际标准刊号', '国内统一刊号'),
    'language': ('language', 'lang', '语种', '语言'),
    'source_database': ('source_database', '数据库', '来源库'),
}


HONOR_HEADERS = {
    '优秀论文': 'is_excellent', '优秀学位论文': 'is_excellent',
    '优秀博士学位论文': 'is_excellent', '优秀硕士学位论文': 'is_excellent',
    '全国百篇': 'is_excellent', '获奖论文': 'is_excellent', '精选论文': 'is_excellent',
    '高被引': 'is_highly_cited', '高被引论文': 'is_highly_cited',
    '热点': 'is_hot', '热点论文': 'is_hot', '高pcsi': 'is_hot', '高下载': 'is_hot',
    '网络首发': 'is_online_first', '优先出版': 'is_online_first',
    **{flag: key for flag, key in FLAG_FIELDS.items()},
    **{key: key for key in FLAG_FIELDS.values()},
}

_HEADER_LOOKUP = {alias.casefold(): key for key, aliases in CSV_ALIASES.items() for alias in aliases}
_NATIVE_KEYS = ('quote_count', 'download_count', 'pcsi', 'native_flags', 'fund', 'album', 'special_topic',
                'sub_topic', 'degree_type', 'publish_date', 'defense_date', 'pages', 'page_count',
                'file_size_kb', 'issn_or_cn', 'language')


def _header_key(header):
    return re.sub(r'\s+', '', (header or '').strip().lstrip('\ufeff')).casefold()


def _row_fields(fields):
    record = {}
    for header, raw in fields:
        key = _header_key(header)
        value = (raw or '').strip() if isinstance(raw, str) else ''
        if not value:
            continue
        if key in HONOR_HEADERS:
            field = HONOR_HEADERS[key]
            flag = next(flag for flag, column in FLAG_FIELDS.items() if column == field)
            if honor_value_enabled(value) or flag in extract_native_flags({'note': value}):
                record[field] = True
        field = _HEADER_LOOKUP.get(key)
        if field == 'native_flags':
            record.setdefault(field, []).append(value)
        elif field in ('fund', 'issn_or_cn'):
            if value not in record.get(field, '').split('; '):
                record[field] = '; '.join(filter(None, (record.get(field), value)))
        elif field and field not in record:
            record[field] = value
    return record


def _tagged_native(*, notes=(), start=(), end=(), standard_number=(), language=()):
    # Preserve semicolons within a value unless they start another named field.
    named = []
    unlabelled = []
    for note in notes:
        key = None
        parts = []
        for part in re.split(r'[;；\n]+', note):
            pair = re.split(r'[:：=]', part, maxsplit=1)
            header = _header_key(pair[0])
            recognized = _HEADER_LOOKUP.get(header) in _NATIVE_KEYS or header in HONOR_HEADERS
            if len(pair) == 2 and recognized:
                if key:
                    named.append((key, '; '.join(parts)))
                key, parts = pair[0], [pair[1]]
            elif key and extract_native_flags({'note': part}):
                unlabelled.append(part)
            elif key:
                parts.append(part)
            else:
                unlabelled.append(part)
        if key:
            named.append((key, '; '.join(parts)))
    native = _row_fields(named)
    if start and not native.get('pages'):
        native['pages'] = start[0] + ('-' + end[0] if end and end[0] != start[0] else '')
    if standard_number:
        native.setdefault('issn_or_cn', '; '.join(standard_number))
    if language:
        native.setdefault('language', language[0])
    if unlabelled:
        native['note'] = unlabelled
    return native


def _record_hash(payload):
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def detect_format(path, text=None, raw_bytes=None):
    suffix = Path(path).suffix.lower()
    if raw_bytes is not None:
        if raw_bytes.startswith(ZIP_MAGIC):
            return 'xlsx'
        if raw_bytes.startswith(OLE_MAGIC):
            return 'xls'
    if suffix in ('.xls', '.xlsx'):
        return suffix[1:]
    if text is None and raw_bytes is not None:
        text = decode_tabular(raw_bytes)
    sample = (text or '').lstrip('\ufeff').lstrip()
    head = sample[:8192]
    if suffix == '.jsonl' or suffix == '.ndjson':
        return 'jsonl'
    if head.startswith('<') and is_markup_table(head):
        return 'xls'
    if suffix == '.xml' or head.startswith(('<?xml', '<Bibliograph')):
        return 'notefirst'
    if suffix == '.enw' or re.search(r'^%0\s+', head, re.M):
        return 'endnote'
    if suffix == '.ris' or re.search(r'^TY\s{1,2}-\s+', head, re.M):
        return 'ris'
    if suffix in ('.csv', '.tsv'):
        return 'csv'
    if re.search(r'^RT\s+', head, re.M) or re.search(r'^T1\s+', head, re.M):
        return 'refworks'
    if head.startswith('{'):
        return 'jsonl'
    first = next(csv.reader(io.StringIO(sample), delimiter=_delimiter(sample)), [])
    if any(_HEADER_LOOKUP.get(_header_key(col)) in ('title', 'title_en') for col in first):
        return 'csv'
    raise ValueError('Unable to detect CNKI export format; pass --format explicitly')


def parse_refworks(text, ref_prefix):
    """Parse CNKI RefWorks .txt export (RT / SR / A1 / A3 / PB / T1 / CL / YR / K1 / AB / LK / DO)."""
    lines = [raw_line.strip() for raw_line in text.lstrip('\ufeff').splitlines()]
    has_rt = any(re.match(r'^RT\s+', line) for line in lines)
    blocks = []
    current = []
    for line in lines:
        if re.match(r'^RT\s+', line) and current:
            blocks.append(current)
            current = [line]
        elif line:
            current.append(line)
        elif not has_rt and current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)

    for idx, lines in enumerate(blocks, 1):
        fields = {}
        last_tag = None
        for line in lines:
            # Real CNKI RefWorks exports sometimes omit the space after A1 (e.g. "A1戴锋").
            match = re.match(r'^([A-Z][A-Z0-9]{1,2})\s+(.*)$', line) or re.match(r'^(A1)([^\sA-Za-z0-9].*)$', line)
            if match:
                last_tag = match.group(1)
                fields.setdefault(last_tag, []).append(match.group(2).strip())
            elif last_tag:
                fields[last_tag][-1] = (fields[last_tag][-1] + ' ' + line).strip()
        if not fields.get('T1') and not fields.get('TI'):
            continue
        raw_blob = '\n'.join(lines)
        advisors = list(fields.get('A2', [])) + list(fields.get('A3', [])) + list(fields.get('ED', []))
        notes = ' '.join(fields.get('NO', []) + fields.get('FD', []))
        if not advisors:
            m = re.search(r'导师[:：]\s*([^;；。\n]+)', notes)
            if m:
                advisors.append(m.group(1).strip())
        institution = (fields.get('PB') or fields.get('AD') or fields.get('JF') or [''])[0]
        # Real CNKI dissertation RefWorks puts degree level ("博士"/"硕士") in CL.
        cl_values = fields.get('CL', [])
        degree_from_cl = ''
        clc_only = []
        for val in cl_values:
            if any(tok in val.lower() for tok in ('博士', '硕士', 'doctor', 'master', 'phd')):
                degree_from_cl = degree_from_cl or val
            else:
                clc_only.append(val)
        degree = (fields.get('M3') or ([degree_from_cl] if degree_from_cl else []) or fields.get('RT') or [''])[0]
        major = (fields.get('M1') or fields.get('T2') or [''])[0]
        if not major:
            m = re.search(r'专业[:：]\s*([^;；。\n]+)', notes)
            if m:
                major = m.group(1).strip()
        raw_lang = (fields.get('LA') or [''])[0].strip(' ;；')
        language = 'zh' if '中文' in raw_lang else ('en' if '英' in raw_lang or raw_lang.lower().startswith('en') else raw_lang or None)
        record = {
            'title': ' '.join(fields.get('T1') or fields.get('TI') or []),
            'title_en': ' '.join(fields.get('T2', [])) if fields.get('M1') else None,
            'author': '; '.join(fields.get('A1', [])),
            'advisors': advisors,
            'institution': institution,
            'major': major,
            'degree': degree,
            'degree_year': (fields.get('YR') or fields.get('PY') or [''])[0],
            'issue_code': (fields.get('IS') or [''])[0],
            'clc_codes': '; '.join(clc_only),
            'keywords': '; '.join(fields.get('K1', []) + fields.get('KW', [])),
            'abstract': ' '.join(fields.get('AB', [])),
            'doi': (fields.get('DO') or [''])[0],
            'cnki_url': (fields.get('LK') or fields.get('UL') or [''])[0],
            'source_database': (fields.get('DS') or fields.get('DB') or ['CNKI'])[0],
            'language': language,
        }
        free_dates, attrs = [], list(fields.get('NO', []))
        for value in fields.get('FD', []):
            if re.search(r'基金|\bNSFC\b|foundation|\bfunding\b', value, re.IGNORECASE) and not re.search(r'[:：=]', value):
                attrs.append('fund: ' + value)
            else:
                free_dates.append(value)
                attrs.append(value)
        record.update(_tagged_native(notes=attrs, start=fields.get('SP', ()),
                                     end=fields.get('EP') or fields.get('OP', ()),
                                     standard_number=fields.get('SN', ())))
        year = record['degree_year']
        for value in (*free_dates, *(f'{year}-{value}' for value in free_dates if re.fullmatch(r'\d{4}', year)), year):
            if date_value := normalize_date(value):
                record.setdefault('publish_date', date_value)
                break
        yield record, f'{ref_prefix}#record={idx}', _record_hash(raw_blob), 'refworks'


def parse_endnote(text, ref_prefix):
    """Parse CNKI EndNote .enw export (%0 / %T / %A / %I / %D / %K / %X / %U / %9 / %+)."""
    blocks = []
    current = []
    for line in text.lstrip('\ufeff').splitlines():
        if line.startswith('%0 ') and current:
            blocks.append(current)
            current = [line]
        elif line.strip():
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)

    for idx, lines in enumerate(blocks, 1):
        fields = {}
        last_tag = None
        for line in lines:
            match = re.match(r'^%([A-Za-z0-9+?!@#*&])\s+(.*)$', line)
            if match:
                last_tag = match.group(1)
                fields.setdefault(last_tag, []).append(match.group(2).strip())
            elif last_tag:
                fields[last_tag][-1] = (fields[last_tag][-1] + ' ' + line.strip()).strip()
        if not fields.get('T'):
            continue
        raw_blob = '\n'.join(lines)
        record = {
            'title': ' '.join(fields.get('T', [])),
            'author': '; '.join(fields.get('A', [])),
            'advisors': fields.get('E', []) + fields.get('+', []),
            'institution': (fields.get('I') or fields.get('J') or [''])[0],
            'major': (fields.get('B') or [''])[0],
            'degree': (fields.get('9') or fields.get('0') or [''])[0],
            'degree_year': (fields.get('D') or [''])[0],
            'keywords': '; '.join(fields.get('K', [])),
            'abstract': ' '.join(fields.get('X', [])),
            'doi': (fields.get('R') or [''])[0],
            'cnki_url': (fields.get('U') or [''])[0],
            'clc_codes': '; '.join(fields.get('L', [])),
            'source_database': (fields.get('W') or ['CNKI'])[0],
        }
        record.update(_tagged_native(notes=fields.get('Z', ()), start=fields.get('P', ()),
                                     standard_number=fields.get('@', ()), language=fields.get('G', ())))
        if date_value := normalize_date((fields.get('8') or [''])[0]):
            record.setdefault('publish_date', date_value)
        yield record, f'{ref_prefix}#record={idx}', _record_hash(raw_blob), 'endnote'


def parse_ris(text, ref_prefix):
    """Parse RIS .ris dissertation export."""
    blocks = []
    current = []
    for line in text.lstrip('\ufeff').splitlines():
        if re.match(r'^TY\s{1,2}-', line) and current:
            blocks.append(current)
            current = [line]
        elif re.match(r'^ER\s{1,2}-', line):
            if current:
                current.append(line)
                blocks.append(current)
                current = []
        elif line.strip():
            current.append(line)
    if current:
        blocks.append(current)

    for idx, lines in enumerate(blocks, 1):
        fields = {}
        last_tag = None
        for line in lines:
            match = re.match(r'^([A-Z][A-Z0-9])\s{1,2}-\s*(.*)$', line)
            if match:
                last_tag = match.group(1)
                if last_tag != 'ER':
                    fields.setdefault(last_tag, []).append(match.group(2).strip())
            elif last_tag:
                fields[last_tag][-1] = (fields[last_tag][-1] + ' ' + line.strip()).strip()
        if not fields.get('TI') and not fields.get('T1'):
            continue
        raw_blob = '\n'.join(lines)
        record = {
            'title': ' '.join(fields.get('TI') or fields.get('T1') or []),
            'author': '; '.join(fields.get('AU') or fields.get('A1') or []),
            'advisors': fields.get('A2', []) + fields.get('ED', []),
            'institution': (fields.get('PB') or fields.get('AD') or [''])[0],
            'major': (fields.get('T2') or fields.get('M1') or [''])[0],
            'degree': (fields.get('M3') or fields.get('TY') or [''])[0],
            'degree_year': (fields.get('PY') or fields.get('Y1') or [''])[0],
            'keywords': '; '.join(fields.get('KW', [])),
            'abstract': ' '.join(fields.get('AB') or fields.get('N2') or []),
            'doi': (fields.get('DO') or [''])[0],
            'cnki_url': (fields.get('UR') or [''])[0],
            'source_database': (fields.get('DB') or ['CNKI'])[0],
        }
        record.update(_tagged_native(notes=fields.get('N1', ()), start=fields.get('SP', ()),
                                     end=fields.get('EP', ()), standard_number=fields.get('SN', ()),
                                     language=fields.get('LA', ())))
        for value in fields.get('DA', []) + fields.get('Y1', []) + fields.get('PY', []):
            if date_value := normalize_date(value.rstrip('/')):
                record.setdefault('publish_date', date_value)
                break
        yield record, f'{ref_prefix}#record={idx}', _record_hash(raw_blob), 'ris'


def parse_notefirst(text, ref_prefix):
    """Parse CNKI NoteFirst XML export with hardened XML parser (no DTD/entities/network)."""
    root = parse_xml(text)
    # NoteFirst files may put their elements in a default namespace.
    for element in root.iter():
        if isinstance(element.tag, str):
            element.tag = etree.QName(element).localname
    nodes = root.xpath('descendant-or-self::Bibliography')
    for idx, node in enumerate(nodes, 1):
        def first(expr):
            vals = [v.strip() for v in node.xpath(expr) if v and v.strip()]
            return vals[0] if vals else ''

        def many(expr):
            return [v.strip() for v in node.xpath(expr) if v and v.strip()]

        titles_zh = many(".//PrimaryTitle/Title[@Lang='zh-CHS']/text()") or many('.//PrimaryTitle/Title/text()')
        titles_en = many(".//PrimaryTitle/Title[@Lang='en']/text()")
        if not titles_zh and not titles_en:
            continue
        abstracts_zh = many(".//Abstracts/Abstract[@Lang='zh-CHS']/text()") or many('.//Abstracts/Abstract/text()')
        abstracts_en = many(".//Abstracts/Abstract[@Lang='en']/text()")
        keywords_zh = many(".//Keywords/Keyword[@Lang='zh-CHS']/text()") or many('.//Keywords/Keyword/text()')
        keywords_en = many(".//Keywords/Keyword[@Lang='en']/text()")
        raw_blob = etree.tostring(node, encoding='unicode')
        record = {
            'title': titles_zh[0] if titles_zh else titles_en[0],
            'title_en': titles_en[0] if titles_en else None,
            'author': '; '.join(many('.//Authors/Info/FullName/text()') or many('.//Author/Name/text()')),
            'advisors': many('.//Advisors/Info/FullName/text()') or many('.//Tutor/text()'),
            'institution': first('.//Publisher/text()') or first('.//DegreeGrantor/text()') or first('.//Organization/text()'),
            'major': first('.//Major/text()') or first('.//Subject/text()'),
            'degree': first('.//Degree/text()') or first('.//Type/text()'),
            'degree_year': first('.//Year/text()') or first('.//PublishYear/text()'),
            'clc_codes': '; '.join(many('.//ClassCode/text()') or many('.//CLC/text()')),
            'keywords': keywords_zh,
            'keywords_en': keywords_en,
            'abstract': ' '.join(abstracts_zh),
            'abstract_en': ' '.join(abstracts_en),
            'doi': first('.//DOI/text()'),
            'cnki_url': first('.//Url/text()') or first('.//URL/text()'),
            'source_database': first('.//DatabaseProvider/text()') or 'CNKI',
        }
        record.update(_notefirst_native(node))
        yield record, f'{ref_prefix}#record={idx}', _record_hash(raw_blob), 'notefirst'


def _notefirst_native(node):
    compact_keys = {key.replace('_', ''): key for key in _NATIVE_KEYS}
    compact_aliases = {'pubdate': 'publish_date', 'filesize': 'file_size_kb',
                       'funding': 'fund', 'citationcount': 'quote_count'}
    values = {}
    for element in node.iterdescendants():
        if not isinstance(element.tag, str):
            continue
        tag = _header_key(element.tag)
        match = compact_keys.get(tag) or compact_aliases.get(tag) or _HEADER_LOOKUP.get(tag)
        if tag in HONOR_HEADERS:
            match = tag
        if match in _NATIVE_KEYS or tag in HONOR_HEADERS:
            value = '; '.join(part.strip() for part in element.itertext() if part.strip())
            if value:
                values.setdefault(match, []).append(value)
    return _row_fields((key, value) for key, parts in values.items() for value in dict.fromkeys(parts))


def _delimiter(text):
    header = text.lstrip().partition('\n')[0]
    return '\t' if '\t' in header else ','


def _parse_rows(rows, ref_prefix, source):
    for idx, row in enumerate(rows, 1):
        record = _row_fields(row.items())
        if record.get('title') or record.get('title_en'):
            raw_blob = json.dumps({key: val for key, val in row.items() if key is not None},
                                  ensure_ascii=False, sort_keys=True)
            yield record, f'{ref_prefix}#row={idx}', _record_hash(raw_blob), source


def _csv_rows(text):
    cleaned = text.lstrip('\ufeff\r\n')
    return csv.DictReader(io.StringIO(cleaned), delimiter=_delimiter(cleaned))


def parse_csv(text, ref_prefix):
    """Parse CSV/TSV dissertation tables with Chinese or English headers."""
    yield from _parse_rows(_csv_rows(text), ref_prefix, 'csv')



def parse_jsonl(text, ref_prefix):
    """Parse newline-delimited JSON dissertation records."""
    for idx, line in enumerate(text.lstrip('\ufeff').splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        obj = json.loads(stripped)
        if not isinstance(obj, dict):
            raise ValueError(f'JSONL line {idx} must be a JSON object')
        yield obj, f'{ref_prefix}#line={idx}', _record_hash(stripped), 'jsonl'


PARSERS = {
    'refworks': parse_refworks,
    'endnote': parse_endnote,
    'notefirst': parse_notefirst,
    'ris': parse_ris,
    'csv': parse_csv,
    'jsonl': parse_jsonl,
}


def iter_records(path, fmt='auto', *, ref_prefix=None, payload=None):
    """Read a CNKI export file and yield (raw_dict, raw_ref, raw_hash, detected_source)."""
    path = Path(path)
    if fmt not in SUPPORTED_FORMATS:
        raise ValueError(f'Unsupported CNKI import format: {fmt}')
    raw_bytes = path.read_bytes() if payload is None else payload
    binary = raw_bytes.startswith((ZIP_MAGIC, OLE_MAGIC))
    text = None if binary else decode_tabular(raw_bytes)
    chosen = detect_format(path, text, raw_bytes) if fmt == 'auto' else fmt
    prefix = ref_prefix or path.name
    if chosen in ('xls', 'xlsx'):
        variant = detect_tabular_variant(raw_bytes, path.suffix)
        if variant == 'xlsx':
            yield from _parse_rows(parse_xlsx_rows(raw_bytes), prefix, 'xlsx')
        elif variant == 'biff_xls':
            yield from _parse_rows(parse_biff_xls_rows(raw_bytes), prefix, 'xls')
        elif variant == 'html_table':
            yield from _parse_rows(parse_html_table_rows(text), prefix, chosen)
        else:
            yield from _parse_rows(_csv_rows(text), prefix, chosen)
    elif text is None:
        raise ValueError('Binary workbook requires an Excel import format')
    else:
        yield from PARSERS[chosen](text, prefix)

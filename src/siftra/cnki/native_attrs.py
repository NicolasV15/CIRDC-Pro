"""Offline readers and normalization for native CNKI export attributes."""
import io
import math
import re
import struct
import unicodedata
import zipfile
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from lxml import etree

ZIP_MAGIC = b'PK\x03\x04'
OLE_MAGIC = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'
NATIVE_FLAGS = ('excellent_thesis', 'highly_cited', 'hot_paper', 'online_first')
FLAG_FIELDS = dict(zip(NATIVE_FLAGS, ('is_excellent', 'is_highly_cited', 'is_hot', 'is_online_first')))
FUND_LEVELS = ('other', 'provincial', 'national')
METRIC_FIELDS = ('quote_count', 'download_count', 'pcsi', 'page_count', 'file_size_kb')


def decode_tabular(raw_bytes):
    if raw_bytes.startswith((b'\xff\xfe', b'\xfe\xff')):
        return raw_bytes.decode('utf-16')
    header = raw_bytes[:200]
    for offset, encoding in ((1, 'utf-16-le'), (0, 'utf-16-be')):
        sample = header[offset::2]
        if len(sample) >= 4 and sample.count(0) > len(sample) / 3:
            return raw_bytes.decode(encoding)
    try:
        return raw_bytes.decode('utf-8-sig')
    except UnicodeDecodeError:
        return raw_bytes.decode('gb18030')


def detect_tabular_variant(raw_bytes: bytes, suffix: str = '') -> str:
    if raw_bytes.startswith(ZIP_MAGIC):
        return 'xlsx'
    if raw_bytes.startswith(OLE_MAGIC):
        return 'biff_xls'
    return 'html_table' if is_markup_table(decode_tabular(raw_bytes)) else 'csv_or_tsv'


def is_markup_table(text):
    return bool(re.search(r'<(?:html\b|!doctype\s+html\b|table\b|(?:\w+:)?workbook\b|\?mso-application\b)', text[:8192], re.IGNORECASE))


def parse_xml(raw):
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, dtd_validation=False)
    if isinstance(raw, str):
        raw = re.sub(r'^\s*<\?xml\s+[^?]*\?>', '', raw.lstrip('\ufeff')).encode()
    root = etree.fromstring(raw, parser=parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError('DTD is unsupported in CNKI XML exports')
    return root


def _cells_to_rows(rows):
    headers = None
    result = []
    for cells in rows:
        if not any(val.strip() for val in cells.values()):
            continue
        if headers is None:
            headers = {col: val.strip() for col, val in cells.items() if val.strip()}
        else:
            result.append({name: cells.get(col, '') for col, name in headers.items()})
    return result


def _texts(node):
    return ''.join(node.xpath(".//*[local-name()='t']/text()"))


def _excel_date_formats(custom):
    builtins = {14, 15, 16, 17, 22, *range(27, 37), *range(50, 59)}
    for key, code in custom.items():
        code = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', '', code.lower())
        if re.search(r'[yd]', code):
            builtins.add(key)
    return builtins


def _excel_date(value, date1904):
    days = int(float(value))
    origin = date(1904, 1, 1) if date1904 else date(1899, 12, 31)
    return (origin + timedelta(days=days - int(not date1904 and days >= 60))).isoformat()


def parse_xlsx_rows(raw_bytes: bytes) -> list[dict[str, str]]:
    """Read cached cell values from the first worksheet, using local ZIP members."""
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as archive:
        names = set(archive.namelist())

        def read(name):
            return parse_xml(archive.read(name))

        shared = []
        if 'xl/sharedStrings.xml' in names:
            shared = [_texts(item) for item in read('xl/sharedStrings.xml').xpath("./*[local-name()='si']")]
        sheets = sorted(name for name in names if re.fullmatch(r'xl/worksheets/sheet[^/]*\.xml', name))
        first = 'xl/worksheets/sheet1.xml'
        if first not in names and not sheets:
            raise ValueError('XLSX has no worksheet')
        root = read(first if first in names else sheets[0])
        date1904 = False
        if 'xl/workbook.xml' in names:
            settings = read('xl/workbook.xml').xpath("./*[local-name()='workbookPr']/@date1904")
            date1904 = bool(settings and settings[0] in ('1', 'true'))
        date_styles = set()
        if 'xl/styles.xml' in names:
            styles = read('xl/styles.xml')
            custom = {int(n.get('numFmtId')): n.get('formatCode', '') for n in
                      styles.xpath("./*[local-name()='numFmts']/*[local-name()='numFmt']")}
            date_formats = _excel_date_formats(custom)
            date_styles = {i for i, xf in enumerate(styles.xpath("./*[local-name()='cellXfs']/*"))
                           if int(xf.get('numFmtId', 0)) in date_formats}
    rows = []
    for row in root.xpath("./*[local-name()='sheetData']/*[local-name()='row']"):
        cells, col = {}, 0
        for cell in row.xpath("./*[local-name()='c']"):
            match = re.match(r'^([A-Z]+)\d+$', cell.get('r', ''))
            if match:
                col = 0
                for letter in match[1]:
                    col = col * 26 + ord(letter) - ord('A') + 1
                col -= 1
            kind = cell.get('t')
            value = cell.xpath("string(./*[local-name()='v'])")
            if kind == 's' and value:
                index = int(value)
                if not 0 <= index < len(shared):
                    raise ValueError('Invalid XLSX shared string index')
                value = shared[index]
            elif kind == 'inlineStr':
                value = _texts(cell)
            elif kind == 'e':
                value = ''
            elif value and kind in (None, 'n') and int(cell.get('s', 0)) in date_styles:
                value = _excel_date(value, date1904)
            cells[col] = value
            col += 1
        rows.append(cells)
    return _cells_to_rows(rows)


def parse_html_table_rows(text: str) -> list[dict[str, str]]:
    if re.search(r'<(?:\w+:)?workbook\b', text[:8192], re.IGNORECASE):
        root = parse_xml(text)
        tables = root.xpath("./*[local-name()='Worksheet']/*[local-name()='Table']")
        return _cells_to_rows(_spreadsheet_rows(tables[0])) if tables else []
    root = etree.HTML(text, parser=etree.HTMLParser(no_network=True, recover=True))
    if root is None:
        return []
    for table in root.xpath('//table'):
        rows = []
        for row in table.xpath('./tr|./thead/tr|./tbody/tr|./tfoot/tr'):
            cells, col = {}, 0
            for cell in row.xpath('./th|./td'):
                cells[col] = ''.join(cell.itertext()).strip()
                span = cell.get('colspan', '')
                col += max(1, min(16384, int(span))) if re.fullmatch(r'[0-9]{1,5}', span) else 1
            rows.append(cells)
        parsed = _cells_to_rows(rows)
        if parsed:
            return parsed
    return []


def _spreadsheet_rows(table):
    for row in table.xpath("./*[local-name()='Row']"):
        cells, col = {}, 0
        for cell in row.xpath("./*[local-name()='Cell']"):
            index = cell.xpath("string(@*[local-name()='Index'])")
            if index:
                col = int(index) - 1
            cells[col] = cell.xpath("string(./*[local-name()='Data'])")
            col += 1 + int(cell.xpath("string(@*[local-name()='MergeAcross'])") or 0)
        yield cells


_END = 0xFFFFFFFE
_FREE = 0xFFFFFFFF


def _u16(data, offset=0):
    return struct.unpack_from('<H', data, offset)[0]


def _u32(data, offset=0):
    return struct.unpack_from('<I', data, offset)[0]


def _ole_workbook(raw):
    if len(raw) < 512 or not raw.startswith(OLE_MAGIC) or _u16(raw, 28) != 0xFFFE:
        raise ValueError('Invalid OLE workbook header')
    shift = _u16(raw, 30)
    if shift not in (9, 12) or _u16(raw, 32) != 6:
        raise ValueError('Invalid OLE sector size')
    size = 1 << shift
    sector_count = len(raw) // size - 1

    def sector(sid):
        if not 0 <= sid < sector_count:
            raise ValueError('Invalid OLE sector')
        start = (sid + 1) * size
        return raw[start:start + size]

    def chain(start, allocation, read):
        parts, visited = [], set()
        while start != _END:
            if start in visited or not 0 <= start < len(allocation):
                raise ValueError('Invalid OLE sector chain')
            visited.add(start)
            parts.append(read(start))
            start = allocation[start]
        return b''.join(parts)

    fat_count = _u32(raw, 44)
    difat_sid, difat_count = struct.unpack_from('<II', raw, 68)
    if max(fat_count, difat_count) > sector_count:
        raise ValueError('Invalid OLE allocation table size')
    locations = list(struct.unpack_from('<109I', raw, 76))
    sector_format = f'<{size // 4}I'
    seen = set()
    for _ in range(difat_count):
        if difat_sid in seen:
            raise ValueError('Invalid OLE DIFAT chain')
        seen.add(difat_sid)
        *entries, difat_sid = struct.unpack(sector_format, sector(difat_sid))
        locations.extend(entries)
    fat_sectors = [sid for sid in locations if sid != _FREE][:fat_count]
    if len(set(fat_sectors)) != fat_count:
        raise ValueError('Invalid OLE FAT sector count')
    fat = [entry for sid in fat_sectors for entry in struct.unpack(sector_format, sector(sid))]
    directory = chain(_u32(raw, 48), fat, sector)
    entries = [directory[i:i + 128] for i in range(0, len(directory), 128)]
    book = None
    for entry in entries:
        if entry[66] != 2:
            continue
        length = _u16(entry, 64)
        if 2 <= length <= 64 and entry[:length - 2].decode('utf-16-le').casefold() in ('workbook', 'book'):
            book = entry
            break
    if book is None:
        raise ValueError('OLE file has no Workbook stream')

    def location(entry):
        start, low, high = struct.unpack_from('<III', entry, 116)
        return start, low if shift == 9 else low + (high << 32)

    start, length = location(book)
    if length >= _u32(raw, 56):
        data = chain(start, fat, sector)
    else:
        mini_fat_bytes = chain(_u32(raw, 60), fat, sector)
        mini_fat = tuple(item[0] for item in struct.iter_unpack('<I', mini_fat_bytes))
        root_sid, root_length = location(entries[0])
        mini_stream = chain(root_sid, fat, sector)[:root_length]

        def mini_sector(sid):
            block = mini_stream[sid * 64:(sid + 1) * 64]
            if len(block) != 64:
                raise ValueError('Invalid OLE mini sector')
            return block

        data = chain(start, mini_fat, mini_sector)
    if length > len(data):
        raise ValueError('Truncated OLE Workbook stream')
    return data[:length]


def _biff_records(stream):
    pos = 0
    while pos + 4 <= len(stream):
        code, length = struct.unpack_from('<HH', stream, pos)
        end = pos + 4 + length
        if end > len(stream):
            raise ValueError('Truncated BIFF record')
        yield pos, code, stream[pos + 4:end]
        pos = end


class _BiffStrings:
    """Handle BIFF Continue boundaries inside Unicode data and trailing runs."""
    def __init__(self, parts):
        self.parts = iter(parts)
        self.chunk = b''
        self.pos = 0

    def _advance(self):
        self.chunk = next(self.parts, b'')
        self.pos = 0
        if not self.chunk:
            raise ValueError('Truncated BIFF string')

    def read(self, size):
        pieces = []
        while size:
            if self.pos == len(self.chunk):
                self._advance()
            count = min(size, len(self.chunk) - self.pos)
            pieces.append(self.chunk[self.pos:self.pos + count])
            self.pos += count
            size -= count
        return b''.join(pieces)

    def string(self):
        remaining = _u16(self.read(2))
        flags = self.read(1)[0]
        rich_runs = _u16(self.read(2)) if flags & 8 else 0
        extension = _u32(self.read(4)) if flags & 4 else 0
        width = 2 if flags & 1 else 1
        chars = []
        while remaining:
            if self.pos == len(self.chunk):
                self._advance()
                width = 2 if self.read(1)[0] & 1 else 1
            count = min(remaining, (len(self.chunk) - self.pos) // width)
            if not count:
                raise ValueError('Misaligned BIFF string continuation')
            part = self.read(count * width)
            chars.append(part if width == 2 else part.decode('latin-1').encode('utf-16-le'))
            remaining -= count
        self.read(4 * rich_runs + extension)
        return b''.join(chars).decode('utf-16-le')


def _rk(raw):
    if raw & 2:
        value = struct.unpack('<i', struct.pack('<I', raw))[0] >> 2
    else:
        value = struct.unpack('<d', struct.pack('<II', 0, raw & ~3))[0]
    return value / 100 if raw & 1 else value


def _biff_cell(code, data, shared, date_styles, date1904):
    style = _u16(data, 4)

    def numeric(value, xf=style):
        if not math.isfinite(value):
            return ''
        if xf in date_styles:
            return _excel_date(value, date1904)
        return str(int(value)) if value == int(value) else str(value)

    if code == 0x00FD:
        return [shared[_u32(data, 6)]]
    if code in (0x0204, 0x00D6):
        return [_BiffStrings([data[6:]]).string()]
    if code == 0x0203:
        return [numeric(struct.unpack_from('<d', data, 6)[0])]
    if code == 0x027E:
        return [numeric(_rk(_u32(data, 6)))]
    if code == 0x00BD:
        return [numeric(_rk(rk), xf) for xf, rk in struct.iter_unpack('<HI', data[4:-2])]
    if code == 0x0205:
        return [str(data[6]) if data[7] == 0 else '']
    if data[12:14] != b'\xff\xff':
        return [numeric(struct.unpack_from('<d', data, 6)[0])]
    return [None if data[6] == 0 else str(data[8]) if data[6] == 1 else '']


def parse_biff_xls_rows(raw_bytes: bytes) -> list[dict[str, str]]:
    """Read the first BIFF8 worksheet, including shared and cached string values."""
    try:
        records = list(_biff_records(_ole_workbook(raw_bytes)))
        if not records or records[0][1] != 0x0809 or _u16(records[0][2]) != 0x0600:
            raise ValueError('Expected a BIFF8 workbook')
        shared, formats, styles, date1904, first_sheet = [], {}, [], False, None
        for index, (_, code, data) in enumerate(records):
            if code == 0x000A:
                break
            if code == 0x002F:
                raise ValueError('Encrypted BIFF workbooks are unsupported')
            if code == 0x0085 and data[5] == 0 and first_sheet is None:
                first_sheet = _u32(data)
            if code == 0x0022:
                date1904 = bool(_u16(data))
            if code == 0x00E0:
                styles.append(_u16(data, 2))
            if code == 0x041E:
                formats[_u16(data)] = _BiffStrings([data[2:]]).string()
            if code == 0x00FC:
                strings = _BiffStrings(_with_continuations(records, index))
                strings.read(4)
                unique = _u32(strings.read(4))
                shared = [strings.string() for _ in range(unique)]
        date_formats = _excel_date_formats(formats)
        date_styles = {i for i, fmt in enumerate(styles) if fmt in date_formats}
        cells, active, pending = {}, False, None
        for index, (pos, code, data) in enumerate(records):
            if code == 0x0809:
                active = _u16(data, 2) == 0x0010 and (first_sheet is None or pos == first_sheet)
            if not active:
                continue
            if code == 0x000A:
                break
            if code == 0x0207 and pending is not None:
                row, col = pending
                cells[row][col] = _BiffStrings(_with_continuations(records, index)).string()
                pending = None
            if code in (0x00FD, 0x0204, 0x00D6, 0x0203, 0x027E, 0x00BD, 0x0006, 0x0205):
                row, col = struct.unpack_from('<HH', data)
                for cell_col, value in enumerate(_biff_cell(code, data, shared, date_styles, date1904), col):
                    if value is None:
                        pending = (row, cell_col)
                        value = ''
                    cells.setdefault(row, {})[cell_col] = value
        if not active:
            raise ValueError('BIFF workbook has no worksheet')
        return _cells_to_rows(cells[row] for row in sorted(cells))
    except (struct.error, IndexError, OverflowError) as exc:
        raise ValueError('Invalid BIFF workbook data') from exc


def _with_continuations(records, index):
    yield records[index][2]
    for next_index in range(index + 1, len(records)):
        _, code, data = records[next_index]
        if code != 0x003C:
            break
        yield data


def _clean(value):
    return ' '.join(str(value).split()) if value is not None else ''


def _decimal_metric(value):
    text = re.sub(r'[\s,，]+', '', _clean(value))
    if not re.fullmatch(r'[+\-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+\-]?[0-9]+)?', text):
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number >= 0 and math.isfinite(float(number)) else None


def parse_int_metric(value) -> int | None:
    number = _decimal_metric(value)
    return int(number) if number is not None and number == number.to_integral_value() and number < 2**63 else None


def parse_float_metric(value) -> float | None:
    number = _decimal_metric(value)
    return float(number) if number is not None else None


def parse_file_size_kb(value) -> int | None:
    match = re.fullmatch(r'([\d ,.，]+)\s*(KB?|MB?|B)?', _clean(value), re.IGNORECASE)
    if not match:
        return None
    number = _decimal_metric(match[1])
    if number is None:
        return None
    unit = (match[2] or 'K').upper()
    size = number * {'B': Decimal(1) / 1024, 'M': 1024, 'MB': 1024}.get(unit, 1)
    return round(size) if size < 2**63 - 1 else None


def parse_pages_and_count(pages_raw, page_count_raw=None) -> tuple[str | None, int | None]:
    pages = _clean(pages_raw) or None
    for raw in (page_count_raw, pages):
        value = _clean(raw).removesuffix('页').strip()
        count = parse_int_metric(value)
        span = re.fullmatch(r'(\d+)\s*[-–—－]\s*(\d+)', value)
        if span and 0 < int(span[1]) <= int(span[2]):
            count = parse_int_metric(int(span[2]) - int(span[1]) + 1)
        if count:
            return pages, count
    return pages, None


def normalize_date(value) -> str | None:
    match = re.fullmatch(r'(\d{4})[-/.年](\d{1,2})(?:(?:[-/.月])(\d{1,2})日?(?:[ T]\d.*)?)?月?', _clean(value))
    if not match:
        return None
    year, month, day = match.groups()
    try:
        normalized = date(int(year), int(month), int(day or 1)).isoformat()
    except ValueError:
        return None
    return normalized if day else normalized[:7]


_NATIONAL_FUND = re.compile(
    r'国家自然科学基金|国家重点研发计划|国家科技重大专项|国家高技术研究发展计划|'
    r'国家重点基础研究发展计划|国家杰出青年科学基金|国家优秀青年科学基金|中国博士后科学基金|'
    r'国防基础科研|国家科技支撑计划|国家科技基础资源调查|(?<![0-9])(?:863|973)(?![0-9])|'
    r'\bnsfc\b|national natural science foundation|national key r&d', re.IGNORECASE)
_PROVINCIAL_FUND = re.compile(
    r'省|市|自治区|教育部|工信部|科技厅|科委|高校基本科研业务费|中央高校|中国科学院|中科院|'
    r'provincial|municipal|ministry of education', re.IGNORECASE)
_GRANT = r'(?:no\.?\s*)?([a-z0-9][a-z0-9./-]*\d[a-z0-9./-]*|\d)'
_GRANT_SUFFIX = re.compile(rf'(?:\s*[\[(（【]\s*{_GRANT}\s*[\])）】]|\s+{_GRANT})$', re.IGNORECASE)


def _fund_item(text):
    match = _GRANT_SUFFIX.search(text)
    name = text[:match.start()].strip() if match else text
    if not name:
        name, match = text, None
    level = 'other'
    if _NATIONAL_FUND.search(name or text):
        level = 'national'
    elif _PROVINCIAL_FUND.search(name or text):
        level = 'provincial'
    return {'name': name, 'grant_no': next(v for v in match.groups() if v) if match else None, 'level': level}


def parse_funds(fund_raw, existing_funds=None) -> tuple[str | None, list[dict], str | None]:
    raw = '; '.join(str(item) for item in fund_raw) if isinstance(fund_raw, (list, tuple)) else str(fund_raw or '')
    items = {}

    def add(item):
        key = (item['name'], item['grant_no'])
        if key not in items or FUND_LEVELS.index(item['level']) > FUND_LEVELS.index(items[key]['level']):
            items[key] = item

    reconstructed = []
    for item in existing_funds if isinstance(existing_funds, (tuple, list)) else ():
        if isinstance(item, dict) and (name := _clean(item.get('name'))):
            grant = _clean(item.get('grant_no')) or None
            level = item.get('level')
            add({'name': name, 'grant_no': grant, 'level': level if level in FUND_LEVELS else _fund_item(name)['level']})
            reconstructed.append(f'{name}({grant})' if grant else name)
        elif isinstance(item, str) and item.strip():
            reconstructed.append(item.strip())
            add(_fund_item(_clean(item)))
    for part in re.split(r'[;；\n]+', raw):
        if text := _clean(part):
            add(_fund_item(text))
    level = max((item['level'] for item in items.values()), key=FUND_LEVELS.index, default=None)
    cleaned = '\n'.join(_clean(line) for line in raw.strip().splitlines() if line.strip())
    return cleaned or '; '.join(reconstructed) or None, list(items.values()), level


def build_advisor_ranks(advisors: list[str], raw_ranks=None) -> list[dict]:
    if (isinstance(raw_ranks, list) and len(raw_ranks) == len(advisors)
            and all(isinstance(rank, dict) and rank.get('name') == name
                    and rank.get('role') in ('primary', 'co_advisor') for name, rank in zip(advisors, raw_ranks))):
        return raw_ranks
    return [{'name': name, 'role': 'primary' if index == 0 else 'co_advisor'} for index, name in enumerate(advisors)]


def source_database_label_for(db_code: str, source_db: str | None = None, degree: str = 'unknown') -> str:
    if db_code == 'CDFD' or degree == 'doctoral':
        return '中国博士学位论文全文数据库'
    if db_code == 'CMFD' or degree == 'master':
        return '中国优秀硕士学位论文全文数据库'
    return '中国学位论文全文数据库'


_FLAG_PATTERNS = tuple(map(re.compile, (
    r'优秀博士学位论文|优秀硕士学位论文|优秀学位论文|优秀论文|全国百篇|获奖论文|精选论文|(?<![\w-])excellent(?:_thesis)?(?![\w-])',
    r'高被引|(?<![\w-])highly_cited(?![\w-])',
    r'热点|高pcsi|高下载|(?<![\w-])hot(?:_paper)?(?![\w-])',
    r'网络首发|优先出版|(?<![\w-])online_first(?![\w-])',
)))
_DATABASE_NAMES = re.compile(r'(?:中国)?(?:优秀)?(?:硕士|博士|学位)(?:学位)?论文(?:全文)?数据库|中国优秀硕士')
_NEGATIVE_FLAG = re.compile(
    r'(?:非|不是|无|未获|未评为|未入选|不属于)\s*(?:优秀博士学位论文|优秀硕士学位论文|优秀学位论文|'
    r'优秀论文|全国百篇|获奖论文|精选论文|高被引(?:论文)?|热点(?:论文)?|高pcsi|高下载|网络首发|优先出版)')


def honor_value_enabled(value):
    text = unicodedata.normalize('NFKC', _clean(value)).casefold()
    if text in ('1', 'true', 'yes', 'y', '是', '有', '√', '✓'):
        return True
    return (parse_int_metric(text) or 0) > 0


def extract_native_flags(raw: dict) -> list[str]:
    sources = []
    for key in ('native_flags', 'honors', 'badges', 'tags', 'note', 'special_topic'):
        value = raw.get(key)
        sources.extend(value if isinstance(value, (list, tuple, set)) else [value])
    content = ' '.join(unicodedata.normalize('NFKC', _clean(value)).casefold() for value in sources)
    content = _NEGATIVE_FLAG.sub('', _DATABASE_NAMES.sub('', content))
    return [flag for flag, pattern in zip(NATIVE_FLAGS, _FLAG_PATTERNS)
            if honor_value_enabled(raw.get(FLAG_FIELDS[flag])) or pattern.search(content)]

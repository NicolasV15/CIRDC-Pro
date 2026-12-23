import io
import json
import sqlite3
import struct
import zipfile
from contextlib import closing

import pytest

from siftra.cnki import importers, index, model, native_attrs, pipeline, schema


def document(payload, filename):
    raw, ref, digest, source = next(importers.iter_records(filename, payload=payload))
    return model.normalize(raw, source=source, raw_ref=ref, raw_hash=digest)['document']


@pytest.mark.parametrize(('filename', 'encoding', 'delimiter'), [
    ('export.csv', 'utf-8-sig', ','),
    ('export.xls', 'gb18030', '\t'),
    ('export.txt', 'utf-16', '\t'),
    ('export.txt', 'utf-16-be', '\t'),
])
def test_custom_delimited_exports(filename, encoding, delimiter):
    import csv
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=delimiter)
    writer.writerow(['\ufeff 题名 ', '学位', '导师', '被引次数', '下载频次', 'PCSI', '备注', '特色标识', '热点',
                     '网络首发', '基金项目', '专辑', '专题栏目', '子栏目', '上网日期', '答辩日期', '页码', '大小', '标准刊号', '语种'])
    writer.writerow(['时钟芯片设计', '工程博士', '李老师;余老师', '1,850', '0', '3.1416', '中国优秀硕士学位论文全文数据库',
                     '高被引', '2', '否', '国家自然科学基金（No. 62174056）\n省自然科学基金[AB123]', '信息科技',
                     '微电子学', '集成电路', '2024/6/5', '2024年5月2日', '1-142', '2.5 MB', '1234-5678', 'zh'])
    doc = document(stream.getvalue().encode(encoding), filename)
    assert (doc['quote_count'], doc['download_count'], doc['pcsi']) == (1850, 0, 3.1416)
    assert doc['native_flags'] == ['highly_cited', 'hot_paper']
    assert doc['degree_type'] == '工程博士' and doc['degree'] == 'doctoral'
    assert doc['source_database_label'] == '中国博士学位论文全文数据库'
    assert doc['advisor_ranks'] == [{'name': '李老师', 'role': 'primary'}, {'name': '余老师', 'role': 'co_advisor'}]
    assert doc['fund_level'] == 'national'
    assert doc['funds'] == [
        {'name': '国家自然科学基金', 'grant_no': '62174056', 'level': 'national'},
        {'name': '省自然科学基金', 'grant_no': 'AB123', 'level': 'provincial'},
    ]
    assert (doc['album'], doc['sub_topic'], doc['publish_date'], doc['defense_date']) == (
        '信息科技', '集成电路', '2024-06-05', '2024-05-02')
    assert (doc['pages'], doc['page_count'], doc['file_size_kb'], doc['issn_or_cn'], doc['language']) == (
        '1-142', 142, 2560, '1234-5678', 'zh')


@pytest.mark.parametrize('markup', [
    ('<!DOCTYPE html><html><table><tr><th colspan="2">题名</th><th>下载</th></tr>'
    '<tr><td colspan="2">功率放大器</td><td>32</td></tr></table></html>'),
    ('<?xml version="1.0" encoding="utf-16"?><?mso-application progid="Excel.Sheet"?>'
    '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">'
    '<Worksheet><Table><Row><Cell><Data>题名</Data></Cell><Cell ss:Index="3"><Data>下载</Data></Cell></Row>'
    '<Row><Cell><Data>功率放大器</Data></Cell><Cell ss:Index="3"><Data>32</Data></Cell></Row></Table></Worksheet></Workbook>'),
])
def test_html_and_spreadsheetml_exports(markup):
    doc = document(markup.encode('utf-16'), 'native.xls')
    assert (doc['title'], doc['download_count']) == ('功率放大器', 32)


def test_openxml_sparse_cells_caches_and_dates():
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, 'w') as book:
        book.writestr('xl/sharedStrings.xml', '<sst><si><r><t>功率</t></r><r><t>放大器</t></r></si></sst>')
        book.writestr('xl/styles.xml', '<styleSheet><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>')
        book.writestr('xl/worksheets/sheet2.xml', '''
          <worksheet><sheetData><row/>
            <row><c r="A2" t="inlineStr"><is><t>题名</t></is></c>
                 <c r="Y2" t="str"><v>最近未使用</v></c>
                 <c r="Z2" t="str"><v>出版日期</v></c>
                 <c r="AA2" t="str"><v>被引</v></c>
                 <c r="AB2" t="str"><v>高被引</v></c></row>
            <row><c r="A3" t="s"><v>0</v></c><c r="Z3" s="1"><v>45458</v></c>
                 <c><f>100+42</f><v>142</v></c><c r="AB3" t="b"><v>1</v></c></row>
          </sheetData></worksheet>
        ''')
    doc = document(payload.getvalue(), 'misnamed.xls')
    assert (doc['title'], doc['publish_date'], doc['quote_count'], doc['native_flags']) == (
        '功率放大器', '2024-06-15', 142, ['highly_cited'])


def _biff_record(code, payload=b''):
    return struct.pack('<HH', code, len(payload)) + payload


def _biff_workbook():
    rec = _biff_record
    def bof(kind):
        return rec(0x0809, struct.pack('<HH', 0x0600, kind))
    def label(row, col, text):
        return rec(0x0204, struct.pack('<HHHHB', row, col, 0, len(text), 1) + text.encode('utf-16-le'))
    def formula(row, col, cache):
        return rec(0x0006, struct.pack('<HHH', row, col, 0) + cache + b'\0' * 8)
    # The shared string starts compressed, switches to UTF-16LE, and includes runs and phonetic data.
    string = struct.pack('<HBHI', 4, 12, 1, 3)
    global_biff = (bof(5) + rec(0x00FC, struct.pack('<II', 2, 2) + string + b'RF')
                   + rec(0x003C, b'\x01' + '芯片'.encode('utf-16-le') + bytes(7) + b'\x04\0\0NSFC')
                   + rec(0x000A))
    return (global_biff + bof(16)
            + label(0, 0, '题名') + label(0, 1, '被引') + label(0, 2, '下载')
            + label(0, 3, '综合指数') + label(0, 4, '专题') + label(0, 5, '基金')
            + label(0, 6, '总页数') + label(0, 7, '标准刊号')
            + rec(0x00FD, struct.pack('<HHHI', 1, 0, 0, 0))
            + rec(0x00BD, struct.pack('<HHHIHIH', 1, 1, 0, (42 << 2) | 2, 0, (1850 << 2) | 2, 2))
            + rec(0x0203, struct.pack('<HHHd', 1, 3, 0, 2.5))
            + formula(1, 4, b'\0' * 6 + b'\xff\xff')
            + rec(0x0207, b'\x02\0\x01' + '射频'.encode('utf-16-le'))
            + rec(0x00FD, struct.pack('<HHHI', 1, 5, 0, 1))
            + rec(0x027E, struct.pack('<HHHI', 1, 6, 0, (124 << 2) | 2))
            + rec(0x00D6, struct.pack('<HHHHB', 1, 7, 0, 9, 0) + b'1234-5678\0\0')
            + rec(0x000A) + bof(16) + label(0, 0, '题名') + label(1, 0, '第二张表') + rec(0x000A))


def _ole_file(workbook, *, mini):
    head = bytearray(512)
    head[:8] = native_attrs.OLE_MAGIC
    struct.pack_into('<HHHHH', head, 24, 62, 3, 0xFFFE, 9, 6)
    end, free = 0xFFFFFFFE, 0xFFFFFFFF
    # FAT is sector 0, directory sector 1, and the remaining sectors hold the workbook.
    struct.pack_into('<9I', head, 40, 0, 1, 1, 0, 4096, 3 if mini else end, int(mini), end, 0)
    struct.pack_into('<109I', head, 76, 0, *(free,) * 108)
    directory = bytearray(512)

    def entry(index, name, kind, start, size):
        offset = index * 128
        encoded = name.encode('utf-16-le') + b'\0\0'
        directory[offset:offset+len(encoded)] = encoded
        struct.pack_into('<HB', directory, offset + 64, len(encoded), kind)
        struct.pack_into('<III', directory, offset + 68, free, free, 1 if kind == 5 else free)
        struct.pack_into('<IQ', directory, offset + 116, start, size)

    if mini:
        payload = workbook.ljust(512, b'\0')
        chain = [0xFFFFFFFD, end, end, end]
        minis = (len(workbook) + 63) // 64
        payload += struct.pack('<128I', *range(1, minis), end, *(free,) * (128 - minis))
        entry(0, 'Root Entry', 5, 2, 512)
        entry(1, 'Workbook', 2, 0, len(workbook))
    else:
        payload = workbook.ljust(4096, b'\0')
        chain = [0xFFFFFFFD, end, *range(3, 10), end]
        entry(0, 'Root Entry', 5, end, 0)
        entry(1, 'Book', 2, 2, 4096)
    return bytes(head) + struct.pack('<128I', *chain, *(free,) * (128 - len(chain))) + directory + payload


@pytest.mark.parametrize('mini', [True, False])
def test_biff8_native_counts_and_sst_continuations(mini):
    payload = _ole_file(_biff_workbook(), mini=mini)
    assert importers.detect_format('export.txt', raw_bytes=payload) == 'xls'
    doc = document(payload, 'export.xls')
    assert (doc['title'], doc['quote_count'], doc['download_count'], doc['pcsi']) == ('RF芯片', 42, 1850, 2.5)
    assert (doc['special_topic'], doc['fund_level'], doc['page_count'], doc['issn_or_cn']) == ('射频', 'national', 124, '1234-5678')


def test_named_notefirst_fields_and_tagged_exports():
    xml = '''<?xml version="1.0" encoding="gb18030"?>
    <Bibliographies xmlns="urn:notefirst"><Bibliography><PrimaryTitle><Title>时钟</Title></PrimaryTitle>
    <Fund>NSFC 62174056</Fund><QuoteCount>0</QuoteCount><DownloadCount>350</DownloadCount><PCSI>2.7</PCSI>
    <Album>信息科技</Album><SpecialTopic>集成电路</SpecialTopic><SubTopic>模拟</SubTopic>
    <PublishDate>2024.06.15</PublishDate><DefenseDate>2024-05</DefenseDate><Pages>142页</Pages>
    <FileSize>512000B</FileSize><DegreeType>工学博士</DegreeType>
    <NativeFlags>优秀博士学位论文;网络首发</NativeFlags><ISSN>1234-5678</ISSN>
    </Bibliography></Bibliographies>'''
    doc = document(xml.encode('gb18030'), 'export.xml')
    assert (doc['title'], doc['quote_count'], doc['download_count'], doc['pcsi']) == ('时钟', 0, 350, 2.7)
    assert (doc['album'], doc['special_topic'], doc['sub_topic'], doc['degree_type']) == ('信息科技', '集成电路', '模拟', '工学博士')
    assert (doc['publish_date'], doc['defense_date'], doc['page_count'], doc['file_size_kb']) == ('2024-06-15', '2024-05', 142, 500)
    assert doc['native_flags'] == ['excellent_thesis', 'online_first']
    assert doc['funds'][0]['grant_no'] == '62174056' and doc['issn_or_cn'] == '1234-5678'

    rw = '''RT Dissertation/Thesis
T1 偏置参考
PB 示例大学
YR 2024
FD 6/15
NO 被引：42；下载：1850；基金：NSFC 62174056；市科技项目（ABC123）
NO 高被引
SP 5
OP 20
LA 中文
IS 06
SN 1234-5678
'''
    doc = document(rw.encode(), 'export.txt')
    assert (doc['quote_count'], doc['download_count'], doc['publish_date'], doc['page_count']) == (42, 1850, '2024-06-15', 16)
    assert doc['fund_level'] == 'national' and len(doc['funds']) == 2
    assert doc['native_flags'] == ['highly_cited']
    assert (doc['issn_or_cn'], doc['issue_code'], doc['language']) == ('1234-5678', '06', 'zh')

    for filename, text in [
        ('export.enw', '%0 Thesis\n%T RF\n%Z 基金: NSFC 62174056\n%Z 高被引\n%P 142\n%8 2024/6/15\n%@ 1234-5678'),
        ('export.ris', 'TY  - THES\nTI  - RF\nN1  - 基金: NSFC 62174056\nN1  - 高被引\nSP  - 142\nDA  - 2024/6/15\nSN  - 1234-5678\nER  -'),
    ]:
        doc = document(text.encode(), filename)
        assert (doc['fund_level'], doc['native_flags'], doc['page_count'], doc['publish_date'], doc['issn_or_cn']) == (
            'national', ['highly_cited'], 142, '2024-06-15', '1234-5678')


def test_native_flags_metrics_and_merge_preserve_provenance():
    title = {'title': '模拟电路', 'cnki_id': 'CMFD:1234'}
    previous = document(json.dumps({
        **title, 'note': '中国优秀硕士学位论文全文数据库；非优秀论文；高被引',
        'quote_count': 12, 'download_count': None, 'pcsi': -1, 'fund': 'NSFC 62174056',
        'advisors': ['张老师', '李老师'],
    }).encode(), 'export.jsonl')
    assert previous['native_flags'] == ['highly_cited'] and previous['pcsi'] is None
    assert previous['source_database_label'] == '中国优秀硕士学位论文全文数据库'
    incoming = document(json.dumps({
        **title, 'honors': '优秀硕士学位论文', 'quote_count': 2, 'download_count': 0, 'pcsi': 2.1,
        'fund': '省科技项目 12345', 'advisors': ['李老师'], 'pages': '142页',
        'file_size_kb': 0, 'file_size': '1M',
    }).encode(), 'export.jsonl')
    merged = model.merge_document({'document': previous}, {'document': incoming})
    assert (merged['quote_count'], merged['download_count'], merged['pcsi'], merged['file_size_kb']) == (12, 0, 2.1, 0)
    assert merged['native_flags'] == ['excellent_thesis', 'highly_cited']
    assert merged['fund_level'] == 'national' and len(merged['funds']) == 2
    assert merged['advisor_ranks'] == [{'name': '李老师', 'role': 'primary'}, {'name': '张老师', 'role': 'co_advisor'}]
    again = model.merge_document({'document': merged}, {'document': incoming})
    assert again['funds'] == merged['funds'] and again['fund'] == merged['fund']
    assert native_attrs.normalize_date('2024-02-30') is None
    assert native_attrs.parse_int_metric('NaN') is None
    assert native_attrs.parse_file_size_kb('1850K') == 1850


def test_native_sqlite_migration_is_atomic_and_rebuilds_search_terms(tmp_path):
    path = tmp_path / 'index.sqlite'
    with closing(index.open_index(path)) as db:
        index.bind_index(db, 'native-fixture')
        doc = document('题名,学位,导师,基金,专题,被引,下载,优秀论文\n时钟源,博士,李老师,NSFC 62174056,半导体,0,25,1'.encode(), 'export.csv')
        with db:
            index._upsert_index_row(db, 1, doc, 'retained')
            for name in ('quote_count', 'download_count', 'fund_level', 'special_topic'):
                db.execute('DROP INDEX docs_' + name)
            for name in schema.SQLITE_NATIVE_COLUMNS:
                db.execute('ALTER TABLE documents DROP COLUMN ' + name)
            db.execute('DROP TABLE paper_advisors')
            db.execute('DELETE FROM metadata_fts')
            db.execute("UPDATE documents SET document='broken'")
    with pytest.raises(json.JSONDecodeError):
        index.open_index(path, database_id='native-fixture')
    with closing(sqlite3.connect(path)) as db, db:
        assert 'quote_count' not in {row[1] for row in db.execute('PRAGMA table_info(documents)')}
        db.execute('UPDATE documents SET document=?', (model.encode(doc),))
    for _ in range(2):
        with closing(index.open_index(path, database_id='native-fixture')) as db:
            assert db.execute('SELECT quote_count,download_count,is_excellent,has_fund,fund_level,document,content_hash FROM documents').fetchone() == (
                0, 25, 1, 1, 'national', model.encode(doc), 'retained')
            assert db.execute('SELECT advisor_name FROM paper_advisors').fetchone() == ('李老师',)
            for term in ('nsfc', '半'):
                assert db.execute('SELECT rowid FROM metadata_fts WHERE metadata_fts MATCH ?', (term,)).fetchall() == [(1,)]
    assert schema.VERSION == 1


def test_directory_import_archives_excel_with_original_extension(tmp_path):
    source = tmp_path / 'incoming'
    source.mkdir()
    for i, ext in enumerate(('xls', 'xlsx'), 1):
        (source / f'export.{ext}').write_text(f'题名\t被引\t学位\t年份\n时钟{i}\t{i}\t博士\t2024', encoding='utf-8')
    assert [p.suffix for p in pipeline._collect_files(source)] == ['.xls', '.xlsx']
    raw = tmp_path / 'raw'
    raw.mkdir()
    config = {'raw_root': str(raw), 'state_dir': str(tmp_path / 'state')}
    assert pipeline._archive(config, source, 'auto') == (2, 2)
    for file in source.iterdir():
        saved = list(raw.rglob('*' + file.suffix))
        assert len(saved) == 1 and saved[0].read_bytes() == file.read_bytes()

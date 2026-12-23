"""Unit tests for the independent siftra.cnki metadata package."""
import json
import sqlite3
from pathlib import Path

import pytest

from siftra.cnki import cjk, importers, index, model, pipeline, probe, provision

SAMPLE_REFWORKS = """RT Dissertation/Thesis
SR 1
A1 张明远
A2 王立新
AD 上海交通大学
PB 上海交通大学
T1 基于28nm CMOS工艺的毫米波低噪声放大器研究
M1 微电子学与固体电子学
M3 博士
YR 2024
CL TN432;TN722.3
K1 低噪声放大器;毫米波;CMOS;噪声系数
AB 本文针对毫米波通信前端需求，基于28nm CMOS工艺设计了一款宽带低噪声放大器，实测噪声系数2.1dB。
LK https://kns.cnki.net/kcms2/article/abstract?dbcode=CDFD&filename=1024839201.nh
DS CNKI

RT Dissertation/Thesis
SR 2
A1 李思涵
A2 陈志强
PB 清华大学
T1 高精度逐次逼近型模数转换器关键技术研究
M1 集成电路科学与工程
M3 硕士
YR 2023
CL TN792
K1 逐次逼近型模数转换器;电容失配校准;低功耗
AB 本文提出了一种面向物联网传感节点的高精度低功耗SAR ADC架构与后台校准方法。
LK https://kns.cnki.net/kcms2/article/abstract?dbcode=CMFD&filename=1023718402.nh
DS CNKI
"""

SAMPLE_NOTEFIRST = """<?xml version="1.0" encoding="utf-8"?>
<Bibliographies>
  <Bibliography>
    <Type>博士论文</Type>
    <PrimaryTitle>
      <Title Lang="zh-CHS">低温CMOS量子比特控制电路中的低抖动锁相环设计</Title>
      <Title Lang="en">Low-Jitter PLL Design in Cryo-CMOS Qubit Control Circuits</Title>
    </PrimaryTitle>
    <Authors><Info><FullName>赵宇航</FullName></Info></Authors>
    <Advisors><Info><FullName>刘建国</FullName></Info></Advisors>
    <Publisher>复旦大学</Publisher>
    <Major>集成电路工程</Major>
    <Year>2025</Year>
    <ClassCode>TN432</ClassCode>
    <Keywords>
      <Keyword Lang="zh-CHS">低温CMOS</Keyword>
      <Keyword Lang="zh-CHS">锁相环</Keyword>
      <Keyword Lang="en">Cryo-CMOS</Keyword>
    </Keywords>
    <Abstracts>
      <Abstract Lang="zh-CHS">针对4K低温环境下的硅基量子计算测控需求，研究低相位噪声锁相环芯片。</Abstract>
      <Abstract Lang="en">This thesis studies a low-phase-noise PLL operating at 4K for qubit control.</Abstract>
    </Abstracts>
    <Url>https://kns.cnki.net/kcms2/article/abstract?dbcode=CDFD&amp;filename=1025910003.nh</Url>
  </Bibliography>
</Bibliographies>
"""

SAMPLE_CSV = """题名,作者,导师,学位授予单位,学位级别,学位年度,专业,中图分类号,关键词,摘要
面向存算一体芯片的SRAM宏单元设计,周子墨,林海涛,北京大学,硕士,2024,微电子与固体电子学,TN432,存算一体;SRAM;低功耗,针对边缘AI推理场景设计高能效存算一体SRAM宏单元。
"""


def test_cjk_tokenization_and_bilingual_concepts():
    indexed = cjk.index_text('基于28nm CMOS工艺的低噪声放大器设计')
    assert '低 噪 声 放 大 器' in indexed
    assert '28nm cmos' in indexed
    groups = cjk.parse_query('LNA 芯片', terms='expand')
    expr = cjk.fts_expression(groups)
    assert '"低 噪 声 放 大 器"' in expr
    assert '"lna"' in expr
    assert '"芯 片"' in expr
    exact = cjk.fts_expression(cjk.parse_query('LNA', terms='exact'))
    assert exact == '"lna"'


def test_importers_and_normalization(tmp_path):
    ref_file = tmp_path / 'sample.txt'
    ref_file.write_text(SAMPLE_REFWORKS, encoding='utf-8')
    nf_file = tmp_path / 'sample.xml'
    nf_file.write_text(SAMPLE_NOTEFIRST, encoding='utf-8')
    csv_file = tmp_path / 'sample.csv'
    csv_file.write_text(SAMPLE_CSV, encoding='utf-8-sig')

    ref_records = list(importers.iter_records(ref_file))
    assert len(ref_records) == 2
    first = model.normalize(ref_records[0][0], source=ref_records[0][3], raw_ref=ref_records[0][1], raw_hash=ref_records[0][2])
    assert first['cnki_id'] == 'CDFD:1024839201.nh'
    assert first['degree'] == 'doctoral'
    assert first['institution'] == '上海交通大学'
    assert first['degree_year'] == 2024
    assert first['document']['advisors'] == ['王立新']

    nf_records = list(importers.iter_records(nf_file))
    assert len(nf_records) == 1
    third = model.normalize(nf_records[0][0], source=nf_records[0][3], raw_ref=nf_records[0][1], raw_hash=nf_records[0][2])
    assert third['cnki_id'] == 'CDFD:1025910003.nh'
    assert third['title_en'] == 'Low-Jitter PLL Design in Cryo-CMOS Qubit Control Circuits'
    assert third['degree'] == 'doctoral'

    csv_records = list(importers.iter_records(csv_file))
    assert len(csv_records) == 1
    fourth = model.normalize(csv_records[0][0], source=csv_records[0][3], raw_ref=csv_records[0][1], raw_hash=csv_records[0][2])
    assert fourth['cnki_id'].startswith('CNKI:')
    assert fourth['degree'] == 'master'


def test_local_import_and_chinese_fts_search(tmp_path):
    exports = tmp_path / 'exports'
    exports.mkdir()
    (exports / 'a.txt').write_text(SAMPLE_REFWORKS, encoding='utf-8')
    (exports / 'b.xml').write_text(SAMPLE_NOTEFIRST, encoding='utf-8')
    (exports / 'c.csv').write_text(SAMPLE_CSV, encoding='utf-8-sig')

    config = {
        'raw_root': str(tmp_path / 'data'),
        'state_dir': str(tmp_path / 'state'),
        'index_path': str(tmp_path / 'state' / 'index.sqlite'),
        'database_id': 'cnki-test-fixture',
    }
    res = pipeline.import_local(config, exports)
    assert res['status'] == 'complete'
    assert res['imported'] == 4
    assert res['index']['documents'] == 4
    assert (tmp_path / 'data' / 'metadata' / 'papers.jsonl').is_file()

    # 2-char Chinese search works!
    two_char = index.search(config, '锁相')
    assert len(two_char['results']) == 1
    assert two_char['results'][0]['cnki_id'] == 'CDFD:1025910003.nh'

    # Bilingual IC concept expansion: English "SAR ADC" finds Chinese "逐次逼近型模数转换器"
    bilingual = index.search(config, 'SAR ADC')
    assert len(bilingual['results']) == 1
    assert bilingual['results'][0]['cnki_id'] == 'CMFD:1023718402.nh'

    # Advisor field search
    advisor = index.search(config, '王立新', field='advisor')
    assert len(advisor['results']) == 1
    assert advisor['results'][0]['cnki_id'] == 'CDFD:1024839201.nh'

    # Re-importing same exports is idempotent
    again = pipeline.import_local(config, exports)
    assert again['index']['documents'] == 4


def test_probe_classification_and_no_bypass():
    assert probe.classify_response(200, 'https://kns.cnki.net/verify/home?captchaType=blockPuzzle', '<title>安全验证</title>') == 'captcha_required'
    assert probe.classify_response(403, 'https://search.cnki.com.cn/Search/ListResult', '403 Forbidden') == 'access_restricted'
    assert probe.classify_response(200, 'https://kns.cnki.net/kcms2/article/abstract', '<title>论文</title>') == 'reachable'


def test_provision_refuses_ieee_database_name(tmp_path, monkeypatch):
    import siftra.profiles as profiles
    monkeypatch.setattr(profiles, 'private_path', lambda p: Path(p).expanduser().resolve())
    cfg = tmp_path / 'cnki.json'
    cfg.write_text(json.dumps({'raw_root': str(tmp_path / 'r'), 'state_dir': str(tmp_path / 's'),
                               'index_path': str(tmp_path / 's' / 'i.sqlite')}))
    for reserved in ('cirdc', 'cirdc_arxiv', 'siftra', 'siftra_arxiv'):
        with pytest.raises(ValueError):
            provision.prepare(cfg, reserved, '127.0.0.1', 3306, tmp_path / 'out.sql')
    out = provision.prepare(cfg, 'siftra_cnki_test', '127.0.0.1', 3306, tmp_path / 'out.sql')
    assert out['status'] == 'prepared_not_executed'
    sql = Path(out['sql']).read_text(encoding='utf-8')
    assert 'CREATE DATABASE `siftra_cnki_test`' in sql
    assert 'GRANT SELECT ON `siftra_cnki_test`.*' in sql


def test_notefirst_rejects_xxe_entities(tmp_path):
    malicious = tmp_path / 'xxe.xml'
    malicious.write_text(
        '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<Bibliographies><Bibliography><PrimaryTitle><Title>&xxe;</Title></PrimaryTitle></Bibliography></Bibliographies>',
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='DTD is unsupported'):
        list(importers.iter_records(malicious, fmt='notefirst'))


def test_real_cnki_refworks_indented_no_space_a1_and_link_doi(tmp_path):
    real_sample = """   RT Dissertation/Thesis
   SR 1
    A1戴锋
   A3 潘中良
   PB 华南师范大学
   T1 三维集成电路热硅通孔的分布研究及热优化管理
   CL 博士
   YR 2026
   IS 09
K1 三维集成电路;热硅通孔;不均匀热源
AB 三维集成电路垂直堆叠热管理研究。
    LA 中文;
   DS CNKI
   LK https://link.cnki.net/doi/10.27154/d.cnki.ghnsu.2026.000131
   DO 10.27154/d.cnki.ghnsu.2026.000131
"""
    path = tmp_path / 'real.txt'
    path.write_text(real_sample, encoding='utf-8')
    recs = list(importers.iter_records(path))
    assert len(recs) == 1
    norm = model.normalize(recs[0][0], source=recs[0][3], raw_ref=recs[0][1], raw_hash=recs[0][2])
    assert norm['author'] == '戴锋'
    assert norm['advisors'] == '潘中良'
    assert norm['institution'] == '华南师范大学'
    assert norm['degree'] == 'doctoral'
    assert norm['db_code'] == 'CDFD'
    assert norm['clc_codes'] is None
    assert norm['cnki_id'] == 'CDFD:d.cnki.ghnsu.2026.000131'
    assert norm['doi'] == '10.27154/d.cnki.ghnsu.2026.000131'
    assert norm['cnki_url'] == 'https://link.cnki.net/doi/10.27154/d.cnki.ghnsu.2026.000131'


def test_institution_taxonomy_canonical_keys_and_overlapping_tiers():
    from siftra.cnki.ic_taxonomy import INSTITUTION_TIERS, classify_institution, normalize_institution_key

    assert {key: len(set(names)) for key, names in INSTITUTION_TIERS.items()} == {
        'me_9': 9, 'me_28': 28, 'cas_ic': 25, 'ic_phd': 51, 'proj_985': 39, 'proj_211': 112,
    }
    assert set(INSTITUTION_TIERS['me_9']) < set(INSTITUTION_TIERS['me_28']) < set(INSTITUTION_TIERS['ic_phd'])
    assert set(INSTITUTION_TIERS['proj_985']) < set(INSTITUTION_TIERS['proj_211'])
    for key, names in INSTITUTION_TIERS.items():
        assert all(key in classify_institution(name)['tiers'] for name in names)
    for name, canonical in (
        ('南京工学院', 'gdnau'),
        ('成都电讯工程学院', 'gdzku'),
        ('西北电讯工程学院', 'gxadu'),
        ('哈尔滨工业大学（深圳）', 'ghgdu'),
        ('山东大学(威海)', 'gshdu'),
        ('华北电力大学 （ 保定 ）', 'ghbbu'),
        ('中国地质大学(武汉)', '中国地质大学'),
        ('中国矿业大学(北京)', '中国矿业大学'),
        ('中国石油大学（华东）', '中国石油大学'),
        ('中国人民解放军国防科技大学', 'ggfku'),
        ('中国电科 55 所', '中国电子科技集团公司第五十五研究所'),
    ):
        assert normalize_institution_key(name) == canonical
    assert normalize_institution_key(None, 'ＧＫＴＹＪ') == 'gdzxs'
    assert classify_institution('中国科学院大学 （ 微电子研究所 ）') == {
        'inst_key': 'gkxgs', 'tiers': ['me_9', 'me_28', 'cas_ic', 'ic_phd'],
    }
    assert classify_institution('中国科学技术大学中国科学院某某研究院')['tiers'] == [
        'me_9', 'me_28', 'cas_ic', 'ic_phd', 'proj_985', 'proj_211',
    ]
    assert classify_institution('东南大学')['tiers'] == ['me_9', 'me_28', 'ic_phd', 'proj_985', 'proj_211']
    assert classify_institution(None)['tiers'] == []


def test_ic_taxonomy_tracks_weights_boundaries_and_exclusions():
    from siftra.cnki.ic_taxonomy import classify_ic_tracks

    assert classify_ic_tracks({'title': '三维集成电路热硅通孔的分布研究及热优化管理'})[0]['key'] == 'packaging_mems'
    assert {r['key'] for r in classify_ic_tracks({'title': '碳纳米管基毫米波器件的单片集成电路研究'})} == {
        'devices_process', 'rf_mmwave',
    }
    assert classify_ic_tracks({'title': '高性能CMOS混频器设计技术研究'})[0]['key'] == 'rf_mmwave'
    for title, key in (
        ('FinFET', 'devices_process'), ('SAR ADC', 'analog_power'), ('功率放大器 PA', 'rf_mmwave'),
        ('RISC-V', 'digital_arch'), ('3D DRAM', 'memory'), ('布局布线', 'eda_test'), ('硅基环路热管', 'packaging_mems'),
    ):
        assert classify_ic_tracks({'title': title})[0]['key'] == key
    assert classify_ic_tracks({'title': 'paper capacitance soil state gate sync CMOS 芯片 集成电路',
                               'major': '电子科学与技术', 'clc_codes': ['TN4']}) == []
    assert classify_ic_tracks({'title': 'FinFET ADC', 'keywords_en': ['ADC', 'ADC', 'SRAM'],
                               'abstract': 'ADC'}) == [
        {'key': 'analog_power', 'is_primary': True, 'score': 8},
        {'key': 'devices_process', 'is_primary': False, 'score': 4},
    ]
    assert classify_ic_tracks({'clc_codes': ['TN302', 'TN399'], 'abstract': '光刻'}) == [
        {'key': 'devices_process', 'is_primary': True, 'score': 5},
    ]
    for title in ('企业突破性技术创新与演化博弈', '超薄离心风扇', '液滴相变', '集成芯片的肿瘤模型', '钙钛矿太阳能电池'):
        assert classify_ic_tracks({'title': title, 'abstract': '薄膜沉积 离子注入 光刻'}) == []
    assert classify_ic_tracks({'title': '液滴相变在芯片热管理中的应用'})[0]['key'] == 'packaging_mems'


def test_index_backfills_taxonomy_and_refreshes_updates_and_deletes(tmp_path):
    from contextlib import closing

    path = tmp_path / 'taxonomy.sqlite'
    doc = {'cnki_id': 'CDFD:fixture1.nh', 'title': 'CMOS混频器', 'institution': '东南大学',
           'dedup_fingerprint': 'fixture', 'abstract_state': 'pending', 'keywords_state': 'pending',
           'quote_count': 42, 'fund': 'NSFC 62174056', 'special_topic': '半导体技术'}
    with closing(index.open_index(path)) as db:
        index.bind_index(db, 'taxonomy-test')
        with db:
            index._upsert_index_row(db, 1, doc, 'a')
            index._upsert_index_row(db, 2, dict(doc, cnki_id='CDFD:fixture2.nh'), 'b', deleted=True)
        assert db.execute('SELECT track_key,is_primary FROM paper_ic_tracks').fetchall() == [('rf_mmwave', 1)]
        assert db.execute('SELECT COUNT(*) FROM paper_institution_tiers WHERE paper_id=1').fetchone() == (5,)
        db.execute('DROP INDEX docs_quote_count')
        db.execute('ALTER TABLE documents DROP COLUMN quote_count')
        for table in ('paper_institution_tiers', 'paper_ic_tracks'):
            db.execute('DROP TABLE ' + table)
    with closing(index.open_index(path, readonly=True)) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE name='paper_ic_tracks'").fetchone() is None
    for empty_tables in (True, False):
        with closing(index.open_index(path, database_id='taxonomy-test')) as db:
            assert db.execute('SELECT paper_id,track_key FROM paper_ic_tracks').fetchall() == [(1, 'rf_mmwave')]
            assert db.execute('SELECT DISTINCT paper_id,inst_key FROM paper_institution_tiers').fetchall() == [(1, 'gdnau')]
            assert db.execute('SELECT quote_count FROM documents WHERE id=1').fetchone() == (42,)
            assert db.execute("SELECT rowid FROM metadata_fts WHERE metadata_fts MATCH 'nsfc'").fetchall() == [(1,)]
            if empty_tables:
                with db:
                    db.execute('DELETE FROM paper_institution_tiers')
                    db.execute('DELETE FROM paper_ic_tracks')
    with closing(index.open_index(path)) as db, db:
        changed = dict(doc, institution='中国电科55所', title='SRAM存储器')
        index._upsert_index_row(db, 1, changed, 'b')
        assert db.execute('SELECT tier_key FROM paper_institution_tiers').fetchall() == [('cas_ic',)]
        assert db.execute('SELECT track_key FROM paper_ic_tracks').fetchall() == [('memory',)]
        index._upsert_index_row(db, 1, changed, 'c', deleted=True)
        assert not db.execute('SELECT 1 FROM paper_institution_tiers').fetchall()
        assert not db.execute('SELECT 1 FROM paper_ic_tracks').fetchall()


def test_refworks_internal_blank_lines_with_rt_headers(tmp_path):
    rt_payload = (
        'RT Dissertation/Thesis\r\n'
        'SR 1\r\n'
        'A1 张三\r\n'
        'T1 开关电源芯片研究\r\n'
        'AB 第一段摘要。\r\n\r\n'
        'TI TPS5430 第二段以常见缩略词开头。\r\n'
        'YR 2007\r\n\r\n'
    )
    rt_file = tmp_path / 'rt.txt'
    rt_file.write_text(rt_payload, encoding='utf-8')
    rt_records = list(importers.iter_records(rt_file))
    assert len(rt_records) == 1
    assert rt_records[0][0]['title'] == '开关电源芯片研究'

    rt_less_payload = 'T1 第一篇无RT\nYR 2024\n\nT1 第二篇无RT\nYR 2025\n'
    rt_less_file = tmp_path / 'rtless.txt'
    rt_less_file.write_text(rt_less_payload, encoding='utf-8')
    assert len(list(importers.iter_records(rt_less_file))) == 2


def test_cnki_index_build_batches_index_dirty_clear(tmp_path):
    from contextlib import nullcontext
    from unittest.mock import Mock

    doc = lambda n: json.dumps(model.normalize({
        'cnki_id': f'CDFD:10260000{n}.nh', 'db_code': 'CDFD', 'degree': 'doctoral',
        'title': f'集成电路论文{n}', 'author': f'作者{n}', 'institution': '清华大学',
        'degree_year': 2026,
    }, source='jsonl', raw_ref=f't#{n}', raw_hash=f'h{n}')['document'], ensure_ascii=False)
    dirty_batches = [
        [
            {'id': 1, 'document': doc(1), 'content_hash': 'h1', 'deleted': 0},
            {'id': 2, 'document': doc(2), 'content_hash': 'h2', 'deleted': 0},
            {'id': 3, 'document': doc(3), 'content_hash': 'h3', 'deleted': 0},
        ],
        [],
    ]
    executed = []

    def fake_query(sql, params=()):
        executed.append((sql, params))
        if 'FROM papers WHERE index_dirty=1' in sql:
            return dirty_batches.pop(0)
        return []

    store = Mock()
    store.config = {
        'index_path': str(tmp_path / 'cnki.sqlite'),
        'database_id': 'cnki-batch-test',
        'batch_size': 250,
        'batch_sleep': 0.0,
    }
    store.transaction.side_effect = lambda: nullcontext()
    store.query.side_effect = fake_query

    result = index.build(store, 'job-batch-1')
    assert result == {'status': 'complete', 'documents': 3}
    dirty_updates = [(sql, params) for sql, params in executed if 'SET index_dirty=0' in sql]
    assert len(dirty_updates) == 1
    assert 'WHERE (id,content_hash) IN ((%s,%s),(%s,%s),(%s,%s))' in dirty_updates[0][0]
    assert dirty_updates[0][1] == (1, 'h1', 2, 'h2', 3, 'h3')


def test_cnki_export_local_streams_to_temp_file_and_matches_manifest(tmp_path):
    import hashlib
    from siftra.cnki.store import LocalStore

    config = {
        'raw_root': str(tmp_path / 'data'),
        'state_dir': str(tmp_path / 'state'),
        'index_path': str(tmp_path / 'state' / 'index.sqlite'),
        'database_id': 'cnki-stream-test',
    }
    store = LocalStore(config)
    try:
        # Empty export works cleanly
        empty_manifest = pipeline._export_local(store)
        assert empty_manifest['records'] == 0
        assert empty_manifest['bytes'] == 0
        assert empty_manifest['sha256'] == hashlib.sha256(b'').hexdigest()

        with store.transaction():
            for n in range(1, 6):
                item = model.normalize(
                    {'title': f'流式导出测试{n}', 'author': f'作者{n}', 'institution': '复旦大学',
                     'degree': 'doctoral', 'degree_year': 2025, 'db_code': 'CDFD'},
                    source='jsonl', raw_ref=f'test#{n}', raw_hash=f'hash-{n}',
                )
                store.upsert(item, 'batch-stream')
        manifest = pipeline._export_local(store)
    finally:
        store.close()

    meta_dir = tmp_path / 'data' / 'metadata'
    exported_bytes = (meta_dir / 'papers.jsonl').read_bytes()
    assert manifest['records'] == 5
    assert manifest['bytes'] == len(exported_bytes)
    assert manifest['sha256'] == hashlib.sha256(exported_bytes).hexdigest()
    lines = exported_bytes.decode('utf-8').splitlines()
    assert len(lines) == 5
    assert [json.loads(line)['paper_id'] for line in lines] == [1, 2, 3, 4, 5]
    assert not list(meta_dir.glob('.staging-*'))

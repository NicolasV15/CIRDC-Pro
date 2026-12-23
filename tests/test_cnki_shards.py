"""Shard coverage, identity, quality and reverse-writeback acceptance cases."""
import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from siftra.cnki import index, model, pipeline, quality, schema, shards
from siftra.cnki.store import LocalStore

SHARD = 'CDFD/CLC/TN4/2026'
DOI = '10.27154/d.cnki.ghnsu.2026.000131'


@pytest.fixture
def config(tmp_path):
    return dict(raw_root=str(tmp_path / 'data'), state_dir=str(tmp_path / 'state'),
                index_path=str(tmp_path / 'state' / 'cnki.sqlite'), database_id='cnki-shards-test')


def record(number=1, **kwargs):
    return dict(title=f'集成电路研究{number}', author=f'作者{number}', institution='示例大学',
                degree='doctoral', degree_year=2026, **kwargs)


def export_file(tmp_path, records, name='batch.jsonl'):
    path = tmp_path / name
    path.write_text(''.join(json.dumps(doc, ensure_ascii=False) + '\n' for doc in records), encoding='utf-8')
    return path


def local_rows(config, table='documents'):
    store = LocalStore(config)
    try:
        return store.query(f'SELECT * FROM {table}')
    finally:
        store.close()


def test_abstract_states_and_refworks_issue(tmp_path):
    for text in (None, '', ' \n '):
        assert quality.classify_abstract_state(text) == 'pending'
    for ending in ('...', '…', '......', '，...'):
        assert quality.classify_abstract_state('研究' * 500 + ending) == 'preview'
    for marker in ('[截断]', '（略）'):
        assert quality.classify_abstract_state('摘要' + marker) == 'preview'
    assert quality.classify_abstract_state('完整短摘要' * 90 + '。') == 'complete'
    path = tmp_path / 'refworks.txt'
    path.write_text(f'RT Dissertation/Thesis\nA1戴锋\nT1 标题\nPB 示例大学\nCL 博士\nYR 2026\nIS 09\nDO {DOI}\nAB ' + '字' * 1000 + '...\n')
    from siftra.cnki.importers import iter_records
    raw, ref, digest, fmt = next(iter_records(path))
    item = model.normalize(raw, source=fmt, raw_ref=ref, raw_hash=digest)
    assert item['document']['issue_code'] == '09'
    assert item['document']['unit_code'] == 'ghnsu'
    assert item['document']['kns_filename'] is None
    assert item['document']['doi_slug'] == 'd.cnki.ghnsu.2026.000131'
    assert item['document']['abstract_state'] == 'preview'


@pytest.mark.parametrize('db_code', shards.DB_CODES)
@pytest.mark.parametrize('scope_type', shards.SCOPE_TYPES)
def test_plan_scope_db_year_validation_and_zero(config, db_code, scope_type):
    shard_id = f'{db_code}/{scope_type}/safe-key/0000'
    snapshot = shards.plan(config, shard_id, 0)
    assert snapshot['coverage']['status'] == 'source_no_data'
    assert shards.status(config)['shards'][shard_id]['status'] == 'source_no_data'
    with pytest.raises(ValueError, match='invalid_shard_id'):
        shards.plan(config, f'{db_code}/{scope_type}/../2026', 1)
    with pytest.raises(ValueError, match='invalid_shard_id'):
        shards.plan(config, f'{db_code}/{scope_type}/safe/1977', 1)


def test_split_parent_and_safe_leaf(config):
    parent = shards.plan(config, SHARD, 6001)
    assert parent['coverage']['status'] == 'split'
    leaf = shards.plan(config, 'CDFD/CLC/TN432/2026', 3000, parent=SHARD)
    assert leaf['shard']['parent_shard_id'] == SHARD
    assert shards.plan(config, 'CDFD/UNIT/ghnsu/2026', 6000)['coverage']['status'] == 'partial'


def test_missing_intervals_overlap_replay_and_evidence(config, tmp_path):
    shards.plan(config, SHARD, 125)
    middle = export_file(tmp_path, [record(n) for n in range(51, 101)])
    snapshot = shards.stage_batch(config, middle, SHARD, '51-100')
    assert snapshot['coverage']['missing_item_ranges'] == ['1-50', '101-125']
    assert snapshot['coverage']['missing_page_ranges'] == ['1-1', '3-3']
    snapshot = shards.stage_batch(config, middle, SHARD, '51-100')
    assert len(snapshot['coverage']['batches']) == 1
    batch = snapshot['coverage']['batches'][0]
    evidence = shards.safe_path(config, batch['evidence_ref'])
    assert evidence.read_bytes() == middle.read_bytes()
    assert hashlib.sha256(evidence.read_bytes()).hexdigest() == batch['sha256']
    for start, end in ((1, 50), (101, 125)):
        source = export_file(tmp_path, [record(n) for n in range(start, end + 1)])
        snapshot = shards.stage_batch(config, source, SHARD, f'{start}-{end}')
    assert snapshot['coverage']['status'] == 'complete'
    assert snapshot['coverage']['collected_unique'] == 125
    assert snapshot['coverage']['missing_page_ranges'] == []
    target = shards.safe_path(config, shards.relative_path(SHARD))
    assert list((target.parent / '.backups').iterdir())


def test_seed_preset_ic_core_552_shards_and_idempotency(config, tmp_path):
    keys = (
        'TN40', 'TN41', 'TN42', 'TN43', 'TN45', 'TN47', 'TN49',
        'TN30', 'TN31', 'TN32', 'TN36', 'TN37', 'TN38',
        'TN70', 'TN71', 'TN72', 'TN73', 'TN74', 'TN75', 'TN76', 'TN77', 'TN78', 'TN79',
    )
    expected = {f'{db}/CLC/{key}/{year}' for db in ('CDFD', 'CMFD') for key in keys for year in range(2015, 2027)}
    with pytest.raises(ValueError, match='unknown_shard_preset'):
        shards.seed_preset(config, 'unknown')
    with pytest.raises(ValueError, match='invalid_shard_plan'):
        shards.seed_preset(config, page_size=51)
    seeded = shards.seed_preset(config)
    assert seeded == {'preset': 'ic-core', 'planned_total': 552, 'created': 552, 'existing': 0,
                      'status_counts': {'pending': 552}}
    catalog = shards.status(config)['shards']
    assert catalog.keys() == expected
    assert all(row['status'] == 'pending' and row['expected_total'] is None and
               row['missing_item_ranges'] == row['missing_page_ranges'] == [] for row in catalog.values())
    partial, complete = 'CDFD/CLC/TN43/2026', 'CDFD/CLC/TN38/2026'
    source = export_file(tmp_path, [record()])
    with pytest.raises(ValueError, match='expected_total_required'):
        shards.stage_batch(config, source, partial, '1-1')
    shards.stage_batch(config, source, partial, '1-1', expected_total=5)
    shards.stage_batch(config, source, complete, '1-1', expected_total=1)
    before = shards.status(config)
    replay = pipeline.seed_shards_local(config)
    assert (replay['created'], replay['existing'], replay['synced']) == (0, 552, 552)
    assert replay['status_counts'] == {'pending': 550, 'partial': 1, 'complete': 1}
    assert shards.status(config) == before
    assert len(shards.read(config, partial)['records']) == 1
    manifests = {row['shard_id']: row for row in local_rows(config, 'manifests')}
    assert manifests.keys() == expected
    assert manifests[partial]['expected_total'] == 5
    assert manifests[complete]['coverage_status'] == 'complete'
    assert manifests['CMFD/CLC/TN79/2015']['coverage_status'] == 'pending'
    assert manifests['CMFD/CLC/TN79/2015']['expected_total'] is None
    assert pipeline.seed_shards_local(config)['skipped'] == 552


def test_ic_me28_cas_unit_scopes():
    codes = shards.IC_ME28_CAS_UNIT_SCOPES
    assert len(codes) == len(set(codes)) == 42
    assert (codes[0], codes[28], codes[-1]) == ('gqhau', 'gwdzs', 'ghtdy')
    assert {'gshju', 'gdzxs', 'gktyj'} <= set(codes)
    assert all(re.fullmatch(r'[a-z0-9._-]{1,64}', code) for code in codes)


def test_seed_preset_ic_me28_cas_1008_shards_and_idempotency(config):
    preset = 'ic-units-me28-cas'
    expected = {f'{db}/UNIT/{code}/{year}' for db in ('CDFD', 'CMFD')
                for code in shards.IC_ME28_CAS_UNIT_SCOPES for year in range(2015, 2027)}
    seeded = shards.seed_preset(config, preset)
    assert seeded == {'preset': preset, 'planned_total': 1008, 'created': 1008, 'existing': 0,
                      'status_counts': {'pending': 1008}}
    before = shards.status(config)
    assert before['shards'].keys() == expected
    assert all(row['status'] == 'pending' and row['expected_total'] is None
               for row in before['shards'].values())
    assert shards.seed_preset(config, preset) == {**seeded, 'created': 0, 'existing': 1008}
    assert shards.status(config) == before


def test_seed_ic_presets_coexist_in_local_manifests(config):
    core = pipeline.seed_shards_local(config, 'ic-core')
    assert core['created'] == core['synced'] == 552
    core_manifests = {row['shard_id']: row for row in local_rows(config, 'manifests')}

    units = pipeline.seed_shards_local(config, 'ic-units-me28-cas')
    assert units['created'] == units['synced'] == 1008
    assert units['status'] == 'complete' and units['skipped'] == 552
    manifests = {row['shard_id']: row for row in local_rows(config, 'manifests')}
    assert len(manifests) == 1560
    assert {key: manifests[key] for key in core_manifests} == core_manifests
    assert all(shards.shard_key(key)['scope_type'] == 'UNIT' for key in manifests.keys() - core_manifests.keys())
    assert all(row['coverage_status'] == 'pending' for row in manifests.values())


def test_mysql_schema_version_remains_one():
    assert schema.VERSION == 1


@pytest.mark.parametrize('unit_code', ['gqhau', 'GQHAU'])
def test_route_export_precise_unit_scope(config, tmp_path, unit_code):
    shard_id = 'CDFD/UNIT/gqhau/2026'
    shards.plan(config, shard_id)
    source = export_file(tmp_path, [record()], f'CDFD_UNIT_{unit_code}_2026_0001-0001_of_0001.jsonl')
    routed = shards.route_export(config, source)
    assert (routed['mode'], routed['shards'], routed['records']) == ('precise_batch', [shard_id], 1)
    assert routed['coverage']['status'] == 'complete'
    assert set(shards.status(config)['shards']) == {shard_id}


def test_route_export_precise_and_auto_modes(config, tmp_path):
    clc, unit, adhoc = 'CDFD/CLC/TN43/2025', 'CMFD/UNIT/ghnsu/2025', 'CDFD/ADHOC/default/2025'
    assert shards.plan(config, clc)['coverage']['status'] == 'pending'
    precise = export_file(tmp_path, [dict(record(n), degree_year=2025) for n in (1, 2)],
                          'CDFD_TN43_2025_0001-0002_of_0005.jsonl')
    first = shards.route_export(config, precise)
    assert (first['mode'], first['shards'], first['records']) == ('precise_batch', [clc], 2)
    assert first['coverage']['status'] == 'partial'
    assert first['coverage']['missing_item_ranges'] == ['3-5']
    assert first['coverage']['missing_page_ranges'] == ['1-1']
    drop = export_file(tmp_path, [
        dict(record(3), title='Resonator thesis', degree_year=2025, clc_codes=['O123', ' tn432 ']),
        dict(record(4), title='Oscillator thesis', degree_year=2025, degree='master', unit_code='GHNSU'),
        dict(record(5), title='Converter thesis', degree_year=2025),
    ], 'CNKI-20261127.jsonl')
    result = pipeline.ingest_export_local(config, drop)
    assert result['routing'] == {'mode': 'auto_route', 'shards': sorted([clc, unit, adhoc]), 'records': 3}
    assert result['imported'] == 3 and result['index']['documents'] == 5
    for ordinal, (shard_id, term) in enumerate(((clc, 'resonator'), (unit, 'oscillator'), (adhoc, 'converter')), 1):
        snapshot = shards.read(config, shard_id)
        batch = snapshot['coverage']['batches'][-1]
        assert batch['routing_mode'] == 'auto_route'
        assert batch['covered_item_range'] == ([1, 1] if shard_id == adhoc else None)
        evidence = shards.safe_path(config, batch['evidence_ref'])
        assert evidence.read_bytes() == drop.read_bytes()
        assert batch['sha256'] == hashlib.sha256(drop.read_bytes()).hexdigest()
        assert snapshot['records'][-1]['raw_ref'] == f"{batch['evidence_ref']}#line={ordinal}"
        assert len(index.search(config, term, field='title')['results']) == 1
    assert shards.status(config, clc)['coverage']['missing_item_ranges'] == ['3-5']
    assert shards.status(config, unit)['coverage']['expected_total'] is None
    assert shards.status(config, unit)['coverage']['status'] == 'partial'
    assert shards.status(config, adhoc)['coverage']['status'] == 'complete'
    assert pipeline.ingest_export_local(config, drop)['skipped'] == 3
    assert shards.route_export(config, precise)['records'] == 2
    assert len(shards.status(config, clc)['coverage']['batches']) == 2
    probed = shards.plan(config, unit, 3)
    assert probed['coverage']['missing_item_ranges'] == ['1-3']
    assert shards.plan(config, unit, 4)['coverage']['missing_item_ranges'] == ['1-4']
    with pytest.raises(ValueError, match='expected_total_conflict'):
        shards.plan(config, clc, 6)


@pytest.mark.parametrize(('name', 'contents', 'shard_id', 'fmt'), [
    ('my-copy.xml', ('<Bibliographies><Bibliography><PrimaryTitle><Title>Filter thesis</Title></PrimaryTitle>'
                     '<Degree>master</Degree><Year>2024</Year><CLC>TN382</CLC></Bibliography></Bibliographies>'),
     'CMFD/CLC/TN38/2024', 'notefirst'),
    ('my-copy.txt', 'RT Dissertation/Thesis\nT1 Filter thesis\nCL 博士\nCL O123.4\nYR 2024\n',
     'CDFD/CLC/O123/2024', 'refworks'),
    ('my-copy.csv', 'title,degree,unit_code\nFilter thesis,master,GHNSU\n',
     'CMFD/UNIT/ghnsu/0000', 'csv'),
])
def test_route_export_drop_in_formats(config, tmp_path, name, contents, shard_id, fmt):
    source = tmp_path / name
    source.write_text(contents, encoding='utf-8')
    assert shards.route_export(config, source)['shards'] == [shard_id]
    batch = shards.read(config, shard_id)['coverage']['batches'][0]
    assert batch['format'] == fmt
    assert shards.safe_path(config, batch['evidence_ref']).read_bytes() == source.read_bytes()


def test_cli_seed_shards_and_ingest_export(config, tmp_path, monkeypatch, capsys):
    from siftra.cnki import __main__ as cli

    def load_local(path, *, database=False):
        assert not database
        return {**config, 'mysql': {'database': 'unused'}}

    monkeypatch.setattr(cli, 'load', load_local)
    args = ['--config', 'private.json']
    assert cli.main([*args, 'seed-shards', '--local', '--page-size', '25']) == 0
    assert json.loads(capsys.readouterr().out)['created'] == 552
    assert not Path(config['index_path']).exists()
    assert cli.main([*args, 'seed-shards', '--local', '--page-size', '25', '--sync']) == 0
    assert json.loads(capsys.readouterr().out)['synced'] == 552
    source = export_file(tmp_path, [record()], 'cdfd_clc_tn43_2026_0001-0001_of_0001.jsonl')
    assert cli.main([*args, 'ingest-export', str(source), '--local', '--format', 'jsonl']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['routing']['coverage']['status'] == 'complete'
    assert result['routing']['coverage']['page_size'] == 25
    assert result['imported'] == 1 and result['synced'] == 1


def test_short_batch_rejected_and_explicit_short_stays_partial(config, tmp_path):
    shards.plan(config, SHARD, 5)
    source = export_file(tmp_path, [record(1)])
    with pytest.raises(ValueError, match='batch_count_mismatch'):
        shards.stage_batch(config, source, SHARD, '1-3')
    assert not shards.read(config, SHARD)['coverage']['batches']
    with pytest.raises(ValueError, match='short_batch_reason_required'):
        shards.stage_batch(config, source, SHARD, '1-3', allow_short_batch=True)
    snapshot = shards.stage_batch(config, source, SHARD, '1-3', allow_short_batch=True, short_reason='源导出缺条')
    assert snapshot['coverage']['missing_item_ranges'] == ['2-5']
    assert snapshot['coverage']['status'] == 'partial'
    snapshot = shards.stage_batch(config, source, SHARD, '2-5')
    assert snapshot['coverage']['missing_item_ranges'] == ['3-5']
    assert snapshot['coverage']['status'] == 'partial'


def test_mismatch_split_and_traversal_rejections(config, tmp_path):
    source = export_file(tmp_path, [record()])
    shards.plan(config, SHARD, 6001)
    with pytest.raises(ValueError, match='shard_requires_split'):
        shards.stage_batch(config, source, SHARD, '1-1')
    for invalid in ('CDFD/CLC/../../2026', 'CDFD/CLC/space key/2026', 'CDFD/CLC/key/2201'):
        with pytest.raises(ValueError):
            shards.plan(config, invalid, 1)
    with pytest.raises(ValueError, match='invalid_dataset_path'):
        shards.safe_path(config, '../escape')
    other = 'CDFD/UNIT/ghnsu/2025'
    shards.plan(config, other, 1)
    with pytest.raises(ValueError, match='batch_shard_mismatch'):
        shards.stage_batch(config, source, other, '1-1')


def test_four_identifier_levels_and_degree_upgrade(config, tmp_path):
    # A fallback-only record is linked to a DOI and later to its KNS filename.
    source = export_file(tmp_path, [record()])
    pipeline.import_local(config, source)
    first = local_rows(config)[0]
    original_id, primary = first['id'], first['cnki_id']
    source = export_file(tmp_path, [record(doi=DOI)])
    pipeline.import_local(config, source)
    source = export_file(tmp_path, [record(doi=DOI.upper(), kns_filename='102600001.NH')])
    pipeline.import_local(config, source)
    rows = local_rows(config)
    assert len(rows) == 1
    assert rows[0]['id'] == original_id and rows[0]['cnki_id'] == primary
    assert rows[0]['kns_filename'] == '102600001.nh'
    aliases = {(row['alias_kind'], row['alias_value']) for row in local_rows(config, 'paper_aliases')}
    assert ('doi', DOI) in aliases
    assert ('doi_slug', 'd.cnki.ghnsu.2026.000131') in aliases
    assert ('kns_filename', '102600001.nh') in aliases
    assert ('cnki_id', 'CDFD:102600001.nh') in aliases
    assert rows[0]['dedup_fingerprint']
    source = export_file(tmp_path, [dict(title='待确认学位', degree_year=2026, db_code='CDMD', filename='unknown.nh')])
    pipeline.import_local(config, source)
    unknown = next(row for row in local_rows(config) if row['title'] == '待确认学位')
    source = export_file(tmp_path, [dict(title='待确认学位', degree_year=2026, db_code='CDFD', degree='doctoral', filename='unknown.nh')])
    pipeline.import_local(config, source)
    upgraded = next(row for row in local_rows(config) if row['title'] == '待确认学位')
    assert upgraded['id'] == unknown['id']
    assert upgraded['db_code'] == 'CDFD' and upgraded['degree'] == 'doctoral'
    assert ('cnki_id', unknown['cnki_id']) in {
        (row['alias_kind'], row['alias_value']) for row in local_rows(config, 'paper_aliases')}


def test_doi_first_primary_stable_after_filename(config, tmp_path):
    source = export_file(tmp_path, [record(doi=DOI)])
    pipeline.import_local(config, source)
    primary = local_rows(config)[0]['cnki_id']
    source = export_file(tmp_path, [record(doi=DOI, kns_filename='102600001.nh')])
    pipeline.import_local(config, source)
    assert local_rows(config)[0]['cnki_id'] == primary


def test_conflicting_strong_identifiers_do_not_merge_by_fingerprint(config, tmp_path):
    source = export_file(tmp_path, [record(kns_filename='a0001.nh'), record(kns_filename='b0002.nh')])
    pipeline.import_local(config, source)
    assert len(local_rows(config)) == 2
    # A bridge that points to both existing papers is rejected and rolled back.
    store = LocalStore(config)
    try:
        with store.transaction():
            store.upsert(model.normalize(record(kns_filename='a0001.nh', doi=DOI), source='jsonl', raw_ref='test', raw_hash='a'), 'a')
        with pytest.raises(ValueError, match='ambiguous_paper_aliases'):
            with store.transaction():
                store.upsert(model.normalize(record(kns_filename='b0002.nh', doi=DOI), source='jsonl', raw_ref='test', raw_hash='b'), 'b')
    finally:
        store.close()


def title_variant(connector, **fields):
    return {**record(advisors=['导师甲', '导师乙']),
            'title': f'芯片物理设计{connector}可靠性分析', **fields}


@pytest.mark.parametrize('first_connector', ['与', '及'])
def test_import_flags_unresolved_connector_variant_before_routing(config, tmp_path, first_connector):
    canonical = title_variant('及', doi=DOI, clc_codes=['TN40'])
    fallback = title_variant('与', clc_codes=['TN42'])
    first, second = (fallback, canonical) if first_connector == '与' else (canonical, fallback)
    pipeline.ingest_export_local(config, export_file(tmp_path, [first]))
    before = {path: shards.safe_path(config, path).read_bytes() for path, _ in shards.snapshots(config)}
    with pytest.raises(model.PaperIdentityError, match='possible_duplicate_paper') as conflict:
        pipeline.ingest_export_local(config, export_file(tmp_path, [second], 'other.jsonl'))
    assert conflict.value.paper_ids == (1,)
    assert len(local_rows(config)) == 1
    assert {path: shards.safe_path(config, path).read_bytes() for path, _ in shards.snapshots(config)} == before


def test_batch_preflight_checks_variants_across_new_shards(config, tmp_path):
    source = export_file(tmp_path, [
        title_variant('与', clc_codes=['TN40']),
        title_variant('及', doi=DOI, clc_codes=['TN42']),
    ])
    with pytest.raises(model.PaperIdentityError, match='possible_duplicate_paper'):
        pipeline.ingest_export_local(config, source)
    assert list(shards.snapshots(config)) == []
    assert local_rows(config) == []


@pytest.mark.parametrize('other', [
    title_variant('及', doi=DOI, advisors=['另一位导师'], clc_codes=['TN40']),
    title_variant('及', doi=DOI, advisors=[], clc_codes=['TN40']),
    title_variant('及', doi=DOI, author='另一位作者', clc_codes=['TN40']),
])
def test_title_variant_requires_matching_advisors_and_thesis_identity(config, tmp_path, other):
    source = export_file(tmp_path, [title_variant('与', clc_codes=['TN40']), other])
    pipeline.ingest_export_local(config, source)
    assert len(local_rows(config)) == 2


def test_redirected_fallback_replays_in_canonical_shard(config, tmp_path):
    canonical = title_variant('及', doi=DOI, clc_codes=['TN40'])
    fallback = title_variant('与', clc_codes=['TN40'])
    pipeline.ingest_export_local(config, export_file(tmp_path, [canonical]))
    weak = model.normalize(fallback, source='jsonl', raw_ref='test', raw_hash='test')['document']
    original = local_rows(config)[0]
    store = LocalStore(config)
    try:
        with store.transaction():
            store.register_aliases(original['id'], weak)
    finally:
        store.close()
    replay = export_file(tmp_path, [fallback], 'old.jsonl')
    for _ in range(2):
        pipeline.ingest_export_local(config, replay)
    assert [(r['id'], r['title'], r['doi']) for r in local_rows(config)] == [
        (original['id'], canonical['title'], DOI),
    ]
    assert len(local_rows(config, 'paper_files')) == 1


def test_rebuild_lock_covers_dirty_job_and_build(config, monkeypatch):
    from unittest.mock import MagicMock, call
    from siftra.cnki import __main__ as cli

    steps = MagicMock(**{'job.return_value': 7, 'build.return_value': {'status': 'complete'}})
    store = MagicMock(config=config, query=steps.query, create_job=steps.job)
    monkeypatch.setattr(cli, 'load', lambda *_args, **_kwargs: config)
    monkeypatch.setattr(cli, 'Store', lambda config: store)
    monkeypatch.setattr(shards, 'writer_lock', steps.lock)
    monkeypatch.setattr(index, 'build', steps.build)
    assert cli.main(['--config', 'private.json', 'rebuild-index']) == 0
    assert steps.mock_calls == [
        call.lock(config), call.lock().__enter__(), call.query('UPDATE papers SET index_dirty=1'),
        call.job('index', {'rebuild': True}), call.build(store, 7), call.lock().__exit__(None, None, None)]


@pytest.mark.parametrize('fields', [{'doi': '10.1234/unused'}, {'kns_filename': 'unused.nh'}])
def test_enrich_identity_rejects_unclaimed_replacement(config, tmp_path, fields):
    pipeline.import_local(config, export_file(tmp_path, [record(), record(2, doi=DOI, kns_filename='old.nh')]))
    first, target = local_rows(config)
    patch = tmp_path / 'patch.json'
    batch = [dict(paper_id=first['id'], doi='10.1234/fill'), dict(paper_id=target['id'], fields=fields)]
    patch.write_text(json.dumps(batch))
    with pytest.raises(model.PaperIdentityError, match='enrich_identity_conflict') as conflict:
        pipeline.enrich_local(config, patch)
    assert conflict.value.paper_ids == (target['id'],)
    assert local_rows(config) == [first, target]
    assert not (Path(config['raw_root']) / 'metadata/.evidence/enrich').exists()
    batch[1]['fields'] = dict(doi='https://doi.org/' + DOI.upper(), kns_filename='OLD.NH')
    patch.write_text(json.dumps(batch))
    assert pipeline.enrich_local(config, patch)['enriched'] == 2
    assert [row['doi'] for row in local_rows(config)] == ['10.1234/fill', DOI]


def test_enrich_exposes_doi_alias_conflict_before_writing(config, tmp_path, monkeypatch, capsys):
    from siftra.cnki import __main__ as cli

    # Seed an already persisted pair with distinct strong identities. Today the first still omits its DOI.
    source = export_file(tmp_path, [
        title_variant('与', kns_filename='first.nh'),
        title_variant('及', doi=DOI, kns_filename='second.nh'),
    ])
    pipeline.import_local(config, source)
    old, new = local_rows(config)
    patch = tmp_path / 'patch.json'
    patch.write_text(json.dumps({
        'paper_id': old['id'], 'cnki_id': old['cnki_id'],
        'fields': {'doi': DOI, 'abstract': 'A complete abstract.', 'abstract_state': 'complete'},
    }))
    monkeypatch.setattr(cli, 'load', lambda *_args, **_kwargs: config)
    assert cli.main(['--config', 'private.json', 'enrich-local', str(patch)]) == 1
    diagnostic = json.loads(capsys.readouterr().err)
    assert diagnostic == {'status': 'failed', 'code': 'ambiguous_paper_aliases',
                          'message': 'ambiguous_paper_aliases', 'exception_type': 'PaperIdentityError',
                          'paper_ids': [old['id'], new['id']]}
    assert local_rows(config) == [old, new]
    assert not list(Path(config['raw_root']).glob('metadata/.evidence/enrich/**/*patch.json'))
    assert len(local_rows(config)) == 2


def test_enrich_all_memberships_reimport_and_incremental_sync(config, tmp_path):
    preview = '截断摘要' * 250 + '...'
    source = export_file(tmp_path, [record(doi=DOI, abstract=preview)])
    second = 'CDFD/TOPIC/chip/2026'
    for shard_id in (SHARD, second):
        shards.stage_batch(config, source, shard_id, '1-1', expected_total=1)
    initial = pipeline.sync_local(config)
    assert initial['synced'] == 2
    unchanged = pipeline.sync_local(config)
    assert unchanged['synced'] == 0 and unchanged['skipped'] == 2
    paper = local_rows(config)[0]
    before = {row['path']: row['sha256'] for row in local_rows(config, 'manifests')}
    patch = tmp_path / 'patch.json'
    patch.write_text(json.dumps(dict(cnki_id=paper['cnki_id'], fields=dict(
        abstract='完整摘要。', abstract_state='complete', abstract_en='Complete abstract.',
        title_en='Chip research', major='集成电路', clc_codes=['TN432']))), encoding='utf-8')
    result = pipeline.enrich_local(config, patch)
    assert result['rewritten'] == 2
    for row in local_rows(config, 'manifests'):
        data = shards.safe_path(config, row['path']).read_bytes()
        assert row['sha256'] == row['digest'] == hashlib.sha256(data).hexdigest()
        assert row['sha256'] != before[row['path']]
        doc = json.loads(data)['records'][0]
        assert doc['abstract'] == '完整摘要。' and doc['abstract_state'] == 'complete'
        assert doc['title_en'] == 'Chip research'
    assert pipeline.sync_local(config)['skipped'] == 2
    # Reexporting the old preview cannot undo Stage 4, in JSON or SQLite.
    shards.stage_batch(config, source, SHARD, '1-1')
    pipeline.sync_local(config)
    row = local_rows(config)[0]
    assert row['abstract'] == '完整摘要。' and row['abstract_state'] == 'complete'
    assert shards.read(config, SHARD)['records'][0]['abstract'] == '完整摘要。'
    assert len(index.search(config, '集成电路', field='major')['results']) == 1
    exported = json.loads((Path(config['raw_root']) / 'metadata' / 'papers.jsonl').read_text().splitlines()[0])
    assert exported['abstract'] == '完整摘要。'
    # Golden snapshots alone reconstruct the enriched database.
    rebuilt = {**config, 'index_path': str(tmp_path / 'rebuild' / 'index.sqlite')}
    pipeline.sync_local(rebuilt)
    assert local_rows(rebuilt)[0]['abstract_state'] == 'complete'
    assert local_rows(rebuilt)[0]['abstract'] == '完整摘要。'


def test_writeback_failure_is_recoverable(config, tmp_path, monkeypatch):
    source = export_file(tmp_path, [record(abstract='内容' * 500 + '...')])
    pipeline.import_local(config, source)
    row = local_rows(config)[0]
    patch = tmp_path / 'patch.json'
    patch.write_text(json.dumps(dict(paper_id=row['id'], abstract='补全成功。', abstract_state='complete')))
    original = shards.write
    monkeypatch.setattr(shards, 'write', lambda *args, **kwargs: (_ for _ in ()).throw(OSError('injected-write-failure')))
    with pytest.raises(OSError, match='injected-write-failure'):
        pipeline.enrich_local(config, patch)
    failed = local_rows(config)[0]
    assert failed['abstract'] == '补全成功。' and failed['shard_dirty'] == 1
    monkeypatch.setattr(shards, 'write', original)
    result = pipeline.sync_local(config)
    assert result['recovered'] == 1
    assert local_rows(config)[0]['shard_dirty'] == 0
    assert shards.read(config, 'CDFD/ADHOC/default/2026')['records'][0]['abstract'] == '补全成功。'


def test_atomic_replace_failure_preserves_prior_and_backup(tmp_path, monkeypatch):
    path = tmp_path / 'snapshot.json'
    shards.atomic_json(path, {'version': 1})
    prior = path.read_bytes()
    monkeypatch.setattr(shards.os, 'replace', lambda *args: (_ for _ in ()).throw(OSError('injected-replace-failure')))
    with pytest.raises(OSError, match='injected-replace-failure'):
        shards.atomic_json(path, {'version': 2})
    assert path.read_bytes() == prior
    assert next((tmp_path / '.backups').iterdir()).read_bytes() == prior
    assert not list(tmp_path.glob('.staging-*'))


def test_atomic_bytes_prunes_old_backups_per_filename_and_preserves_on_failure(tmp_path, monkeypatch):
    target = tmp_path / 'snapshot.json'
    other = tmp_path / 'other.json'
    shards.atomic_bytes(other, b'other-v1\n')
    shards.atomic_bytes(other, b'other-v2\n')

    versions = [f'v{n}\n'.encode() for n in range(1, 6)]
    for payload in versions:
        shards.atomic_bytes(target, payload)
        # Ensure strictly monotonic mtime across fast test writes.
        backups = sorted((tmp_path / '.backups').glob('snapshot.json.*'), key=lambda p: p.stat().st_mtime_ns)
        if backups:
            newest = backups[-1]
            now_ns = max(b.stat().st_mtime_ns for b in backups) + 1_000_000
            os.utime(newest, ns=(now_ns, now_ns))

    retained = sorted((tmp_path / '.backups').glob('snapshot.json.*'), key=lambda p: p.stat().st_mtime_ns)
    assert len(retained) == shards.DEFAULT_MAX_BACKUPS == 2
    assert [p.read_bytes() for p in retained] == [b'v3\n', b'v4\n']
    other_backups = list((tmp_path / '.backups').glob('other.json.*'))
    assert len(other_backups) == 1 and other_backups[0].read_bytes() == b'other-v1\n'

    # Failure during os.replace must not prune existing backups or drop the staged prior backup.
    monkeypatch.setattr(shards.os, 'replace', lambda *args: (_ for _ in ()).throw(OSError('injected-replace-failure')))
    with pytest.raises(OSError, match='injected-replace-failure'):
        shards.atomic_bytes(target, b'v6\n')
    after_failure = list((tmp_path / '.backups').glob('snapshot.json.*'))
    assert len(after_failure) == 3
    assert b'v5\n' in [p.read_bytes() for p in after_failure]


def test_plan_children_atomic_and_idempotent_backfill(config):
    parent = 'CMFD/CLC/TP391/2024'
    shards.plan(config, parent, expected_total=100)
    children = [f'CMFD/CLC/TP391.{d}/2024' for d in range(10)]
    with pytest.raises(ValueError, match='parent_is_not_split'):
        shards.plan_children(config, parent, children)

    shards.plan(config, parent, expected_total=6420)
    partial = shards.plan_children(config, parent, children[:3])
    assert partial == {'parent': parent, 'planned_total': 3, 'created': 3, 'existing': 0}

    full = shards.plan_children(config, parent, children)
    assert full == {'parent': parent, 'planned_total': 10, 'created': 7, 'existing': 3}
    catalog = shards.status(config)['shards']
    assert catalog[parent]['status'] == 'split'
    for child in children:
        assert catalog[child]['status'] == 'pending'
        assert shards.read(config, child)['shard']['parent_shard_id'] == parent


def test_enrich_batch_validation_no_partial_acceptance(config, tmp_path):
    pipeline.import_local(config, export_file(tmp_path, [record()]))
    row = local_rows(config)[0]
    patch = tmp_path / 'patch.json'
    patch.write_text(json.dumps([dict(paper_id=row['id'], major='新专业'), dict(paper_id=999999, major='未知')]))
    with pytest.raises(ValueError, match='unknown_enrich_paper'):
        pipeline.enrich_local(config, patch)
    assert local_rows(config)[0]['major'] is None
    patch.write_text(json.dumps(dict(paper_id=row['id'], references=[])))
    with pytest.raises(ValueError, match='unsupported_enrich_fields'):
        pipeline.enrich_local(config, patch)


def test_cli_commands_use_declared_local_config(config, tmp_path, monkeypatch, capsys):
    from siftra.cnki import __main__ as cli
    monkeypatch.setattr(cli, 'load', lambda *args, **kwargs: config)
    assert cli.main(['--config', 'private.json', 'shard-plan', '--db-code', 'CDFD', '--scope-type', 'CLC',
                     '--scope-key', 'TN4', '--year', '2026', '--expected-total', '1']) == 0
    source = export_file(tmp_path, [record()])
    assert cli.main(['--config', 'private.json', 'stage-batch', str(source), '--shard', SHARD, '--items', '1-1']) == 0
    assert cli.main(['--config', 'private.json', 'shard-status', SHARD]) == 0
    assert cli.main(['--config', 'private.json', 'sync-local']) == 0
    patch = tmp_path / 'patch.json'
    patch.write_text(json.dumps(dict(paper_id=1, major='集成电路')))
    assert cli.main(['--config', 'private.json', 'enrich-local', str(patch)]) == 0
    assert local_rows(config)[0]['major'] == '集成电路'
    capsys.readouterr()


@pytest.fixture(scope='module')
def mysql_options(tmp_path_factory):
    """Own a private socket-only server; never use an existing service."""
    import getpass
    import shutil
    import subprocess
    import tempfile
    import time

    from siftra.cnki.schema import connection
    server = shutil.which('mariadbd') or shutil.which('mysqld')
    installer = shutil.which('mariadb-install-db')
    if not server or not installer:
        pytest.skip('isolated SQL server tools unavailable')
    data = tmp_path_factory.mktemp('cnki-sql')
    with tempfile.TemporaryDirectory(prefix='cnki-socket-') as runtime:
        socket = str(Path(runtime) / 'test.sock')
        log = data / 'server.log'
        with log.open('wb') as stream:
            subprocess.run([installer, '--no-defaults', '--datadir=' + str(data / 'db'),
                            '--auth-root-authentication-method=normal', '--skip-test-db'],
                           check=True, stdout=stream, stderr=subprocess.STDOUT, timeout=30)
            process = subprocess.Popen([server, '--no-defaults', '--datadir=' + str(data / 'db'),
                                        '--socket=' + socket, '--pid-file=' + str(data / 'server.pid'),
                                        '--skip-networking', '--innodb-buffer-pool-size=64M',
                                        '--user=' + getpass.getuser()], stdout=stream, stderr=subprocess.STDOUT)
            options = dict(unix_socket=socket, user='root')
            try:
                deadline = time.monotonic() + 20
                while True:
                    if process.poll() is not None:
                        pytest.fail('isolated SQL server exited: ' + log.read_text())
                    try:
                        db = connection(options, database=False)
                        db.close()
                        break
                    except Exception:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.05)
                yield options
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def test_mysql_schema_sync_enrich_and_mirror(config, tmp_path, mysql_options, monkeypatch, capsys):
    from siftra.cnki import __main__ as cli
    from siftra.cnki.schema import connection, initialize, inspect
    from siftra.cnki.store import Store
    options = {**mysql_options, 'database': 'cnki_wo1_test'}
    db = connection(mysql_options, database=False)
    with db.cursor() as cur:
        cur.execute('CREATE DATABASE cnki_wo1_test CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
    db.close()
    db = connection(options)
    identity = initialize(db)
    assert inspect(db, identity)['status'] == 'ready'
    assert inspect(db, 'incorrect-identity')['status'] == 'incompatible'
    db.close()
    config = {**config, 'mysql': options, 'database_id': identity}
    Path(config['state_dir']).mkdir(parents=True)
    Path(config['raw_root']).mkdir(parents=True)
    monkeypatch.setattr(cli, 'load', lambda *args, **kwargs: config)
    assert cli.main(['--config', 'private.json', 'db-check']) == 0
    assert cli.main(['--config', 'private.json', 'doctor']) == 0
    source = export_file(tmp_path, [record(doi=DOI, abstract='字' * 1000 + '...')])
    for shard_id in (SHARD, 'CDFD/UNIT/ghnsu/2026'):
        shards.stage_batch(config, source, shard_id, '1-1', expected_total=1)
    store = Store(config)
    try:
        first = pipeline.sync_mysql(store)
        assert first['imported'] == 2 and first['index']['documents'] == 1
        paper = store.query('SELECT * FROM papers')[0]
        assert paper['abstract_state'] == 'preview' and paper['unit_code'] == 'ghnsu'
        assert len(store.query('SELECT * FROM paper_files')) == 2
        assert pipeline.sync_mysql(store)['skipped'] == 2
        source = export_file(tmp_path, [record(doi=DOI, kns_filename='102600001.nh')])
        pipeline.import_mysql(store, source)
        assert len(store.query('SELECT * FROM papers')) == 1
        assert store.paper('CDFD:102600001.nh')['id'] == paper['id']
        patch = tmp_path / 'patch.json'
        patch.write_text(json.dumps(dict(paper_id=paper['id'], abstract='完整。', abstract_state='complete', major='微电子')))
        assert cli.main(['--config', 'private.json', 'enrich', str(patch)]) == 0
        # A previous reader transaction must be closed to observe another connection's commit.
        store.db.rollback()
        assert store.paper(paper_id=paper['id'])['document']['abstract'] == '完整。'
        manifests = store.query('SELECT * FROM manifests')
        for manifest in manifests:
            digest = hashlib.sha256(shards.safe_path(config, manifest['path']).read_bytes()).hexdigest()
            assert manifest['sha256'] == manifest['digest'] == digest
        mirrored = local_rows(config)
        assert mirrored[0]['abstract_state'] == 'complete'
        assert mirrored[0]['kns_filename'] == '102600001.nh'
        assert len(local_rows(config, 'paper_files')) == 3
        assert len(local_rows(config, 'manifests')) == 3
        assert local_rows(config, 'paper_aliases')
        assert cli.main(['--config', 'private.json', 'sync']) == 0
        store.db.rollback()
        preview = export_file(tmp_path, [record(doi=DOI, abstract='字' * 1000 + '...')])
        shards.stage_batch(config, preview, SHARD, '1-1')
        pipeline.sync_mysql(store)
        assert store.paper(paper_id=paper['id'])['abstract'] == '完整。'
    finally:
        store.close()
    capsys.readouterr()

    assert cli.main(['--config', 'private.json', 'seed-shards', '--preset', 'ic-core', '--sync']) == 0
    seeded = json.loads(capsys.readouterr().out)
    assert seeded['created'] == seeded['synced'] == 552
    assert seeded['status_counts'] == {'pending': 552}
    long_unit = 'unit-' + 'x' * 59
    source = export_file(tmp_path, [record(2, clc_codes=['TN432']), record(3, unit_code=long_unit)],
                         'arbitrary-drop.jsonl')
    assert cli.main(['--config', 'private.json', 'ingest-export', str(source)]) == 0
    ingested = json.loads(capsys.readouterr().out)
    routed_shard = 'CDFD/CLC/TN43/2026'
    unit_shard = f'CDFD/UNIT/{long_unit}/2026'
    assert ingested['routing'] == {'mode': 'auto_route', 'records': 2, 'shards': [routed_shard, unit_shard]}
    assert ingested['index']['documents'] == 3
    store = Store(config)
    try:
        manifests = {row['shard_id']: row for row in store.query('SELECT * FROM manifests')}
        assert len(manifests) == 556
        assert manifests[routed_shard]['expected_total'] is None
        assert manifests[routed_shard]['coverage_status'] == 'partial'
        assert manifests['CMFD/CLC/TN79/2015']['coverage_status'] == 'pending'
        assert manifests[unit_shard]['coverage_status'] == 'partial'
        unit_paper = store.query('SELECT unit_code,document FROM papers WHERE title=%s', (record(3)['title'],))[0]
        assert unit_paper['unit_code'] is None and json.loads(unit_paper['document'])['unit_code'] == long_unit
    finally:
        store.close()
    assert len(local_rows(config, 'manifests')) == 556
    assert any(row['unit_code'] == long_unit for row in local_rows(config))
    assert cli.main(['--config', 'private.json', 'ingest-export', str(source), '--no-index', '--no-export']) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay['skipped'] == 556 and replay['index'] is replay['export'] is None


def test_missing_text_keeps_preview_state_and_keywords(config, tmp_path):
    pipeline.import_local(config, export_file(tmp_path, [record(abstract='字' * 1000 + '...', keywords=['电路'])]))
    pipeline.import_local(config, export_file(tmp_path, [record()]))
    row = local_rows(config)[0]
    assert row['abstract_state'] == 'preview' and row['abstract']
    assert row['keywords_state'] == 'complete' and row['keywords'] == '电路'


def test_attested_complete_survives_reexport_and_rebuild(config, tmp_path):
    preview = '字' * 1000 + '...'
    source = export_file(tmp_path, [record(doi=DOI, abstract=preview)])
    pipeline.import_local(config, source)
    patch = tmp_path / 'patch.json'
    attested = '正文' * 600 + '...'
    patch.write_text(json.dumps(dict(paper_id=1, abstract=attested, abstract_state='complete')))
    pipeline.enrich_local(config, patch)
    pipeline.import_local(config, source)
    rebuilt = {**config, 'index_path': str(tmp_path / 'rebuild.sqlite')}
    pipeline.sync_local(rebuilt)
    assert local_rows(rebuilt)[0]['abstract_state'] == 'complete'
    assert local_rows(rebuilt)[0]['abstract'] == attested


def test_recovery_keeps_newly_staged_records(config, tmp_path, monkeypatch):
    first = export_file(tmp_path, [record(abstract='字' * 1000 + '...')])
    shards.stage_batch(config, first, SHARD, '1-1', expected_total=2)
    pipeline.sync_local(config)
    patch = tmp_path / 'patch.json'
    patch.write_text(json.dumps(dict(paper_id=1, abstract='已补全。', abstract_state='complete')))
    original = shards.write
    monkeypatch.setattr(shards, 'write', lambda *args: (_ for _ in ()).throw(OSError('injected')))
    with pytest.raises(OSError):
        pipeline.enrich_local(config, patch)
    monkeypatch.setattr(shards, 'write', original)
    second = export_file(tmp_path, [record(2)])
    shards.stage_batch(config, second, SHARD, '2-2')
    pipeline.sync_local(config)
    rows = local_rows(config)
    assert len(rows) == 2
    assert rows[0]['abstract'] == '已补全。'
    assert len(shards.read(config, SHARD)['records']) == 2
    assert pipeline.sync_local(config)['skipped'] == 1


def test_enrich_requires_synced_source_before_commit(config, tmp_path):
    source = export_file(tmp_path, [record()])
    shards.stage_batch(config, source, SHARD, '1-1', expected_total=2)
    pipeline.sync_local(config)
    second = export_file(tmp_path, [record(2)])
    shards.stage_batch(config, second, SHARD, '2-2')
    patch = tmp_path / 'patch.json'
    patch.write_text(json.dumps(dict(paper_id=1, major='待补充')))
    with pytest.raises(ValueError, match='enrich_requires_sync'):
        pipeline.enrich_local(config, patch)
    assert local_rows(config)[0]['major'] is None
    pipeline.sync_local(config)
    pipeline.enrich_local(config, patch)
    assert local_rows(config)[0]['major'] == '待补充'


def test_writeback_uses_one_canonical_id_across_shards(config, tmp_path):
    source = export_file(tmp_path, [record(doi=DOI)])
    shards.stage_batch(config, source, SHARD, '1-1', expected_total=1)
    second = 'CDFD/UNIT/ghnsu/2026'
    source = export_file(tmp_path, [record(kns_filename='102600001.nh')])
    shards.stage_batch(config, source, second, '1-1', expected_total=1)
    pipeline.sync_local(config)
    canonical = local_rows(config)[0]['cnki_id']
    assert shards.read(config, SHARD)['records'][0]['cnki_id'] == canonical
    assert shards.read(config, second)['records'][0]['cnki_id'] == canonical


def test_slug_identifier_extracts_unit_without_full_doi():
    item = model.normalize(record(cnki_id='CDFD:d.cnki.ghnsu.2026.000131'),
                           source='jsonl', raw_ref='test', raw_hash='test')
    assert item['unit_code'] == 'ghnsu'
    assert item['doi_slug'] == 'd.cnki.ghnsu.2026.000131'
    assert item['kns_filename'] is None


def test_legacy_sqlite_backfill_and_identity_guard(config):
    db = index.open_index(config['index_path'])
    index.bind_index(db, config['database_id'])
    legacy = dict(cnki_id='CDFD:legacy.nh', db_code='CDFD', filename='legacy.nh',
                  degree='doctoral', title='旧索引', abstract='字' * 1000 + '...', degree_year=2026)
    with db:
        db.execute('INSERT INTO documents(id,cnki_id,db_code,filename,degree,title,document,content_hash) '
                   'VALUES (1,?,?,?,?,?,?,?)', ('CDFD:legacy.nh', 'CDFD', 'legacy.nh', 'doctoral',
                                              '旧索引', json.dumps(legacy), 'old'))
    db.close()
    row = local_rows(config)[0]
    assert row['dedup_fingerprint'] and row['abstract_state'] == 'preview'
    assert ('kns_filename', 'legacy.nh') in {
        (a['alias_kind'], a['alias_value']) for a in local_rows(config, 'paper_aliases')}
    with pytest.raises(ValueError, match='another database'):
        LocalStore({**config, 'database_id': 'wrong-identity'})
    assert local_rows(config)[0]['id'] == 1


def test_empty_export_is_explicit_failure(config, tmp_path):
    path = tmp_path / 'empty.txt'
    path.write_text('RT Dissertation/Thesis\nYR 2026\n')
    with pytest.raises(ValueError, match='empty_export'):
        pipeline.import_local(config, path)
    with pytest.raises(ValueError, match='empty_export'):
        pipeline.ingest_export_local(config, path)
    path.write_text('')
    with pytest.raises(ValueError, match='empty_export'):
        shards.route_export(config, path)


def test_large_shard_alias_merge():
    records = []
    merger = shards.RecordMerger(records)
    for n in range(6000):
        doc = model.normalize(record(n), source='jsonl', raw_ref='test', raw_hash=str(n))['document']
        merger.add(doc)
    old = records[5999]['cnki_id']
    richer = model.normalize(record(5999, doi=DOI), source='jsonl', raw_ref='test', raw_hash='new')['document']
    merger.add(richer)
    assert len(records) == 6000
    assert records[5999]['cnki_id'] == old and records[5999]['doi'] == DOI


def test_sync_avoids_duplicate_find_document_and_deduplicates_alias_queries(config, tmp_path, monkeypatch):
    shards.plan(config, SHARD, 2)
    source = export_file(tmp_path, [
        record(1, doi='10.27154/d.cnki.ghnsu.2026.000201', filename='1026000201.nh'),
        record(2, doi='10.27154/d.cnki.ghnsu.2026.000202', filename='1026000202.nh'),
    ])
    shards.stage_batch(config, source, SHARD, '1-2')

    # Verify shards.snapshots(include_digest=True) reads each shard file only once
    read_calls = []
    real_read_with_digest = shards.read_with_digest

    def spy_read_with_digest(cfg, shard_id):
        read_calls.append(shard_id)
        return real_read_with_digest(cfg, shard_id)

    monkeypatch.setattr(shards, 'read_with_digest', spy_read_with_digest)

    store = LocalStore(config)
    try:
        find_calls = []
        alias_selects = []
        real_find = store.find_document
        real_query = store.query

        def spy_find(doc):
            find_calls.append(doc['cnki_id'])
            return real_find(doc)

        def spy_query(sql, params=()):
            if 'FROM paper_aliases WHERE' in sql:
                alias_selects.append(sql)
            return real_query(sql, params)

        monkeypatch.setattr(store, 'find_document', spy_find)
        monkeypatch.setattr(store, 'query', spy_query)

        res = pipeline._sync(store, publish_jsonl=False)
        assert res['imported'] == 2
        assert read_calls == [SHARD]
        # 1 find_document per paper during sync (no double lookup) + 2 during writeback identity verification
        assert len(find_calls) == 4
        # 1 batched alias lookup per upserted paper (not 2-3x per paper)
        assert len(alias_selects) == 2

        # With pending dirty row + shard change: _sync passes existing=existing so upsert skips 2nd find_document
        with store.transaction():
            store.query('UPDATE documents SET shard_dirty=1 WHERE id=1')
            store.query('DELETE FROM manifests')
        find_calls.clear()
        alias_selects.clear()
        res2 = pipeline._sync(store, publish_jsonl=False)
        assert res2['imported'] == 2
        # 2 during _sync (1 per paper) + 1 during _writeback for paper 1
        assert len(find_calls) == 3
        assert len(alias_selects) == 2

        # Direct upsert(item, batch_id, existing=row) skips find_document; default existing=None calls it
        existing_row = real_query('SELECT * FROM documents WHERE id=1')[0]
        item = pipeline._item(json.loads(existing_row['document']))
        find_calls.clear()
        with store.transaction():
            store.upsert(item, 'direct-with-existing', existing=existing_row)
        assert find_calls == []
        with store.transaction():
            store.upsert(item, 'direct-default')
        assert len(find_calls) == 1
    finally:
        store.close()


def test_writeback_batches_paper_files_and_updates_catalog_once(config, tmp_path, monkeypatch):
    shard_a, shard_b = 'CDFD/CLC/TN40/2026', 'CDFD/CLC/TN41/2026'
    shards.plan(config, shard_a, 2)
    shards.plan(config, shard_b, 2)
    shards.stage_batch(config, export_file(tmp_path, [record(1), record(2)], 'a.jsonl'), shard_a, '1-2')
    shards.stage_batch(config, export_file(tmp_path, [record(3), record(4)], 'b.jsonl'), shard_b, '1-2')
    pipeline.sync_local(config)

    # Verify shards.write(..., update_catalog=False) skips catalog write
    catalog_path = shards.safe_path(config, 'catalogInfo/shards.json')
    catalog_writes = []
    real_atomic_json = shards.atomic_json

    def spy_atomic_json(path, value):
        if Path(path) == catalog_path:
            catalog_writes.append(path)
        return real_atomic_json(path, value)

    monkeypatch.setattr(shards, 'atomic_json', spy_atomic_json)
    snap_a = shards.read(config, shard_a)
    snap_a['coverage']['updated_at'] = '2026-01-01T00:00:00Z'
    shards.write(config, snap_a, update_catalog=False)
    assert catalog_writes == []

    # Mark all 4 shard papers dirty plus 1 orphan dirty paper without paper_files membership
    store = LocalStore(config)
    try:
        with store.transaction():
            orphan = model.normalize(record(99), source='jsonl', raw_ref='orphan#1', raw_hash='orh')
            orphan_res = store.upsert(orphan, 'orphan-batch')
            store.query('UPDATE documents SET shard_dirty=1')
        # Touch coverage timestamps on both shards so catalog actually changes on writeback
        for sid in (shard_a, shard_b):
            snap = shards.read(config, sid)
            snap['coverage']['updated_at'] = '2026-01-02T00:00:00Z'
            shards.write(config, snap, update_catalog=False)

        queries = []
        real_query = store.query

        def spy_query(sql, params=()):
            queries.append((sql, params))
            return real_query(sql, params)

        monkeypatch.setattr(store, 'query', spy_query)
        rewritten = pipeline._writeback(store)
        assert rewritten == 2
        # Catalog updated and fsynced only ONCE after both shards were written
        assert len(catalog_writes) == 1
        pf_queries = [sql for sql, _ in queries if 'FROM paper_files WHERE paper_id IN' in sql]
        dirty_clears = [(sql, params) for sql, params in queries if 'SET shard_dirty=0 WHERE id IN' in sql]
        assert len(pf_queries) == 1
        assert len(dirty_clears) == 1
        assert len(dirty_clears[0][1]) == 4
        # Orphan paper without membership stays shard_dirty=1
        remaining = real_query('SELECT id FROM documents WHERE shard_dirty=1')
        assert [row['id'] for row in remaining] == [orphan_res['paper_id']]
    finally:
        store.close()


def test_enrich_caches_shard_sha256_and_manifest_per_path(config, tmp_path, monkeypatch):
    shards.plan(config, SHARD, 3)
    shards.stage_batch(config, export_file(tmp_path, [record(1), record(2), record(3)]), SHARD, '1-3')
    pipeline.sync_local(config)

    rows = local_rows(config)
    patch_file = tmp_path / 'batch_patch.json'
    patch_file.write_text(json.dumps([
        {'paper_id': row['id'], 'abstract': f'补全后的完整摘要内容{row["id"]}。' * 15, 'abstract_state': 'complete'}
        for row in rows
    ], ensure_ascii=False), encoding='utf-8')

    store = LocalStore(config)
    try:
        manifest_checks = []
        paper_file_checks = []
        real_query = store.query

        def spy_query(sql, params=()):
            if sql == 'SELECT sha256 FROM manifests WHERE path=%s':
                manifest_checks.append(params)
            elif sql == 'SELECT path FROM paper_files WHERE paper_id=%s':
                paper_file_checks.append(params)
            return real_query(sql, params)

        monkeypatch.setattr(store, 'query', spy_query)
        result = pipeline._enrich(store, patch_file)
        assert result['status'] == 'complete'
        assert result['enriched'] == 3
        assert result['rewritten'] == 1
        # All 3 patches share one shard: manifest + sha256 verified ONCE, paper_files queried once per patch
        assert len(manifest_checks) == 1
        assert len(paper_file_checks) == 3
    finally:
        store.close()

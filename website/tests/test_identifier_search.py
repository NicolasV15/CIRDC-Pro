import json
import runpy
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from cirdc.web import app, arxiv, cnki, fulltext, index, ranking
from cirdc.web.query import (
    article_number, arxiv_doi_identifier, ieee_doi_fallback_target, normalize_doi,
    strip_identifier_wrappers, xplore_article_number,
)
from cirdc.web.settings import connect
from cirdc.web.unified_search import _encode_cursor, _fingerprint, unified_search
from test_cnki_reader import cnki_catalog  # noqa: F401
from test_web import website  # noqa: F401


IEEE_NUMBER = '11650497'
IEEE_DOI = '10.1109/netps70564.2026.11650497'
XPLORE = f'https://www.ieeexplore.ieee.org/abstract/document/{IEEE_NUMBER}/?x=1#top'
HISTORIC_DOI = '10.1109/test.2025.9000001'
CNKI_DOI = '10.27154/d.cnki.fixture.2024.000001'
ARXIV_DOI = '10.48550/arXiv.0704.0001v2'


@pytest.mark.parametrize('value', [
    '"10.1109/NETPS70564.2026.11650497"',
    '【（doi： 10.1109/NETPS70564.2026.11650497）；】。',
    '《‘https://doi.org/10.1109/NETPS70564.2026.11650497’》',
    'http://dx.doi.org/10.1109%2FNETPS70564.2026.11650497]),',
    '%22DOI%2010.1109/NETPS70564.2026.11650497%22',
])
def test_doi_wrappers(value):
    assert normalize_doi(value) == IEEE_DOI


def test_doi_preserves_balanced_internal_markup():
    doi = '10.1002/(SICI)1099-0844(199912)17:4<290::AID-CBF849>3.0.CO;2-P'
    assert normalize_doi(f'「[{doi}]」,') == doi.lower()
    assert normalize_doi('10.1000/example](ok)') == '10.1000/example](ok)'
    assert strip_identifier_wrappers('(one)(two)') == '(one)(two)'
    assert strip_identifier_wrappers('[(one])') == '[(one])'
    for value in ('10.1234/', '10.1234/]);', '10.1234/a%20b', '10.1234/a%00b', '10.1234/a%0Ab'):
        assert normalize_doi(value) is None


def test_xplore_and_number_bounds():
    assert xplore_article_number(f'『“{XPLORE}”』。') == IEEE_NUMBER
    assert xplore_article_number('https://ieeexplore.ieee.org.example/document/11650497') is None
    assert article_number('（１２３）') == '123'
    assert article_number('123', allow_bare=False) is None
    assert article_number('0' * 64) == '0' * 64
    assert article_number('1' * 65) is None
    assert ieee_doi_fallback_target(IEEE_DOI) == (IEEE_NUMBER, 2026)
    assert ieee_doi_fallback_target('10.1109/6560732') == ('6560732', None)
    assert ieee_doi_fallback_target('10.1234/test.2026.11650497') is None


@pytest.mark.parametrize('value, expected', [
    ('10.48550/arXiv.2401.12345v2', ('2401.12345', 2)),
    ('https://doi.org/10.48550/arXiv.2401.12345', ('2401.12345', None)),
    ('“doi:10.48550/ARXIV.HEP-TH/9901001V3”', ('hep-th/9901001', 3)),
])
def test_arxiv_official_doi(value, expected):
    assert arxiv_doi_identifier(value) == arxiv.resolve(value) == expected


def test_arxiv_prefixed_and_wrapped_identifiers():
    assert arxiv.resolve('【ARXIV: HEP-TH/9901001V2】') == ('hep-th/9901001', 2)
    assert arxiv.resolve('(https://ARXIV.ORG/PDF/HEP-TH/9901001V2.PDF)。') == ('hep-th/9901001', 2)


def row(number, doi, year, *, author_id='9'):
    return {'number': number, 'data': {
        'doi': doi, 'articleTitle': f'Fixture paper {number}', 'publicationYear': str(year),
        'publicationNumber': '32', 'articleContentType': 'Journals',
        'authors': [{'id': author_id, 'preferredName': 'Test Author'}],
    }, 'abstract_state': 'pending', 'keywords_state': 'pending'}


@pytest.fixture
def records(website):
    ieee = row(IEEE_NUMBER, IEEE_DOI, 2026)
    with closing(connect('search.sqlite')) as db:
        index.put_rows(db, [
            ieee, row('9000001', '', 2024), row('9000002', '10.1109/other', 2025),
            row('9000003', '', 2023), row('9000004', '', 1990),
            row('9000005', '10.1234/author-paper', 2026, author_id=IEEE_NUMBER),
            row('9000006', '10.1109/exact.2025.9000006', 2025),
        ])
        index.save_meta(db, phase='ready', authors_phase='ready', checked_at=index.now())
        db.commit()
    return ieee


@pytest.mark.parametrize('search', [index.search, ranking.top])
@pytest.mark.parametrize('totals', ['include', 'defer', 'only'])
def test_ieee_blank_doi_fallback_preserves_filters(records, search, totals):
    options = {'q': HISTORIC_DOI, 'field': 'authors', 'totals': totals, 'venue_any': '32', 'year_from': '2024'}
    result = search(options)
    assert [item['number'] for item in result['items']] == ([] if totals == 'only' else ['9000001'])
    assert result['total'] == (None if totals == 'defer' and search is index.search else 1)
    assert result['query'] == {'terms': 'expand', 'doi': HISTORIC_DOI,
                               'match_reason': 'ieee_doi_number_fallback', 'fallback_number': '9000001'}
    for conflict in ({'venue_any': '4'}, {'year_from': '2025'}, {'abstract_state': 'complete'}, {'author_id': '999'}):
        blocked = search({**options, **conflict})
        assert blocked['items'] == []
        assert 'match_reason' not in blocked['query']


def test_ieee_identifier_fallback_rejects_wrong_doi_or_year(records):
    for search in (index.search, ranking.top):
        for number in ('9000002', '9000003'):
            result = search({'q': f'10.1109/test.2025.{number}'})
            assert result['total'] == 0
            assert 'match_reason' not in result['query']
        without_year = search({'q': '10.1109/9000004'})
        assert without_year['items'][0]['number'] == '9000004'
        direct = search({'q': '10.1109/exact.2025.9000006'})
        assert direct['items'][0]['number'] == '9000006'
        assert 'match_reason' not in direct['query']


def test_ieee_existing_doi_takes_priority_over_blank_candidate(records):
    with closing(connect('search.sqlite')) as db:
        db.execute('UPDATE docs SET doi=? WHERE number=?', (HISTORIC_DOI, '9000006'))
        db.commit()
    for search in (index.search, ranking.top):
        result = search({'q': HISTORIC_DOI})
        assert [item['number'] for item in result['items']] == ['9000006']
        assert 'match_reason' not in result['query']


@pytest.mark.parametrize('search', [index.search, ranking.top])
def test_ieee_blank_doi_fallback_cannot_run_with_a_cursor(records, search):
    result = search({'q': HISTORIC_DOI, 'cursor': 'present', 'totals': 'only'})
    assert result['total'] == 0 and 'match_reason' not in result['query']


@pytest.fixture(scope='module')
def demo_arxiv_catalog(tmp_path_factory):
    tools = Path(__file__).resolve().parents[1] / 'tools'
    demo = runpy.run_path(str(tools / 'arxiv_demo.py'))
    return demo['DemoCatalog'](demo['prepare'](tmp_path_factory.mktemp('identifier-arxiv') / 'arxiv.sqlite'))


@pytest.fixture
def identifier_client(website, records, cnki_catalog, demo_arxiv_catalog, monkeypatch, tmp_path):
    monkeypatch.setattr(arxiv, 'configured_catalog', lambda: demo_arxiv_catalog)
    profile = tmp_path / 'cnki-profile.json'
    profile.write_text(json.dumps(cnki_catalog.config))
    monkeypatch.setenv('CIRDC_CNKI_READER_CONFIG', str(profile))
    with closing(sqlite3.connect(cnki_catalog.config['index_path'])) as db:
        db.execute("INSERT INTO paper_aliases(alias_kind,alias_value,paper_id) VALUES ('doi_slug',?,1)",
                   (CNKI_DOI.split('/', 1)[1],))
        db.commit()

    class FixtureStore:
        def __init__(self, config):
            pass

        def execute(self, sql, values):
            assert sql == 'SELECT * FROM papers WHERE number=%s'
            assert values == (IEEE_NUMBER,)
            return [records]

        def close(self):
            pass

    monkeypatch.setattr(app, 'Store', FixtureStore)
    monkeypatch.setattr(fulltext, 'status', lambda: {'enabled': False, 'phase': 'missing'})
    with TestClient(app.create_app(website, reader_auth='public')) as client:
        yield client


def get(client, path, **params):
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('path', ['/api/papers', '/api/agent/v1/papers'])
def test_ieee_single_source_exact_queries_keep_explicit_filters(identifier_client, path):
    client = identifier_client
    for field, query in [('authors', IEEE_DOI), ('body', IEEE_DOI), ('body', XPLORE), ('authors', XPLORE)]:
        opts = {'q': f'“{query}”', 'field': field}
        result = get(client, path, **opts)
        assert result['items'][0]['number'] == IEEE_NUMBER
        if field == 'body':
            assert result['fulltext']['enabled'] is False
            assert result['total_exact'] is True
        assert get(client, path, **opts, abstract_state='complete')['total'] == 0
    assert get(client, path, q=XPLORE, field='authors', totals='only')['items'] == []
    assert get(client, path, q=XPLORE, field='authors', author_unidentified='1')['total'] == 0
    assert get(client, path, q=IEEE_NUMBER, field='authors')['items'][0]['number'] == '9000005'
    assert get(client, path, q=IEEE_NUMBER, field='body')['items'] == []


def test_arxiv_single_source_exact_queries_keep_explicit_filters(identifier_client):
    path = '/api/arxiv/papers'
    for field in ('title', 'authors', 'categories', 'abstract'):
        result = get(identifier_client, path, q=f'（“https://doi.org/{ARXIV_DOI}”）', field=field)
        assert result['items'][0]['arxiv_id'] == '0704.0001'
        assert result['items'][0]['requested_version'] == 2
    assert get(identifier_client, path, q=ARXIV_DOI, field='authors', year_from=2008)['total'] == 0
    assert get(identifier_client, path, q=ARXIV_DOI, field='title', category='cs.AI')['total'] == 0


@pytest.mark.parametrize('field', ['title', 'author', 'body', 'advisor', 'institution', 'major', 'keywords', 'abstract', 'clc'])
def test_cnki_single_source_exact_queries_keep_explicit_filters(identifier_client, field):
    path = '/api/cnki/papers'
    for query in (f'“{CNKI_DOI}”', f'【https://doi.org/{CNKI_DOI}】。', '“CDFD:1024839201.nh”'):
        assert get(identifier_client, path, q=query, field=field)['items'][0]['cnki_id'] == 'CDFD:1024839201.nh'
    assert get(identifier_client, path, q=f'doi:{CNKI_DOI}', field=field, degree='master')['total'] == 0


def test_cnki_unprefixed_filename_is_metadata_only_for_all_field(cnki_catalog):
    assert cnki.resolve(f'“doi:{CNKI_DOI}”') == (None, CNKI_DOI.split('/', 1)[1])
    assert cnki_catalog.search('1024839201.nh')['total'] == 1
    assert cnki_catalog.search('1024839201.nh', field='advisor')['total'] == 0


@pytest.mark.parametrize('path', ['/api/search/unified', '/api/agent/v1/search'])
@pytest.mark.parametrize('options, expected', [
    ({'sources': 'ieee', 'venue_any': '4', 'abstract_state': 'complete', 'year_from': '2027'},
     (['filters_bypassed'], ['year_from', 'venue_any', 'abstract_state'], None, [])),
    ({'sources': 'cnki'}, (['source_unselected'], [], None, ['ieee'])),
    ({'sources': 'arxiv'}, (['source_unselected'], [], None, ['ieee'])),
    ({'sources': 'ieee', 'field': 'categories'}, (['field_bypassed'], [], 'categories', [])),
    ({'sources': 'ieee', 'field': 'body', 'abstract_state': 'complete', 'view': 'top'},
     (['field_bypassed', 'filters_bypassed'], ['abstract_state'], 'body', [])),
])
def test_unified_identifier_fallback_contract(identifier_client, path, options, expected):
    defer = get(identifier_client, path, q=f'“{IEEE_DOI}”', totals='defer', **options)
    only = get(identifier_client, path, q=f'“{IEEE_DOI}”', totals='only', **options)
    reasons, filters, field, unselected = expected
    for value in (defer, only):
        assert value['total'] == 1 and value['total_exact'] is True and value['next_cursor'] is None
        assert value['sources']['ieee']['status'] == 'ok'
        assert value['query']['doi'] == IEEE_DOI
        assert value['identifier_fallback'] == {
            'kind': 'doi', 'normalized': IEEE_DOI, 'reasons': reasons, 'bypassed_filters': filters,
            'bypassed_field': field, 'matched_sources': ['ieee'], 'unselected_sources': unselected,
            'match_reason': None,
        }
    assert [(item['source'], item['number']) for item in defer['items']] == [('ieee', IEEE_NUMBER)]
    assert only['items'] == []


@pytest.mark.parametrize('params, kind, source, normalized', [
    ({'q': XPLORE, 'source': 'arxiv', 'field': 'authors'}, 'number', 'ieee', IEEE_NUMBER),
    ({'q': ARXIV_DOI, 'sources': 'arxiv', 'field': 'body'}, 'doi', 'arxiv', ARXIV_DOI.lower()),
    ({'q': 'ARXIV:0704.0001V2', 'sources': 'arxiv', 'category': 'cs.AI'}, 'arxiv_id', 'arxiv', '0704.0001v2'),
    ({'q': f'https://doi.org/{CNKI_DOI}', 'sources': 'ieee'}, 'doi', 'cnki', CNKI_DOI),
    ({'q': '1024839201.nh', 'sources': 'cnki', 'field': 'advisor'}, 'cnki_id', 'cnki', '1024839201.nh'),
])
def test_unified_resolves_each_identifier_kind(identifier_client, params, kind, source, normalized):
    result = get(identifier_client, '/api/search/unified', **params)
    assert result['total'] == 1 and result['items'][0]['source'] == source
    assert result['identifier_fallback']['kind'] == kind
    assert result['identifier_fallback']['normalized'] == normalized
    if source == 'arxiv':
        assert result['items'][0]['submitted_at']


def test_unified_ieee_doi_number_fallback_provenance_and_cursor(identifier_client):
    path = '/api/agent/v1/search'
    params = {'q': HISTORIC_DOI, 'sources': 'ieee', 'field': 'authors', 'venue_any': '4'}
    result = get(identifier_client, path, **params)
    assert result['items'][0]['number'] == '9000001'
    assert result['query']['fallback_number'] == '9000001'
    fallback = result['identifier_fallback']
    assert fallback['reasons'] == ['field_bypassed', 'filters_bypassed', 'ieee_doi_number_fallback']
    assert fallback['match_reason'] == 'ieee_doi_number_fallback'
    cursor = _encode_cursor({'q': _fingerprint(params, ['ieee'], 'authors', 'relevance', 'all', 20), 'id': True})
    after = get(identifier_client, path, **params, cursor=cursor)
    assert after['items'] == [] and 'identifier_fallback' not in after


def test_unified_does_not_reclassify_author_ids_or_accept_unverified_ieee_hits(identifier_client):
    result = get(identifier_client, '/api/search/unified', q=IEEE_NUMBER, field='authors', sources='ieee', venue_any='4')
    assert result['total'] == 0 and 'identifier_fallback' not in result

    def ieee_search(params):
        assert params['field'] == 'all'
        return {'items': [{'number': IEEE_NUMBER, 'doi': '10.1109/unrelated'}], 'query': {'doi': IEEE_DOI}}

    result = unified_search({'q': IEEE_DOI, 'sources': 'arxiv'}, ieee_search=ieee_search, arxiv_catalog=None)
    assert result['total'] == 0 and 'identifier_fallback' not in result


def test_top_k_text_search_never_sets_exact_identifier_flag(identifier_client):
    result = get(identifier_client, '/api/papers', q='Fixture paper', view='top', k='5')
    assert result['items'] and 'exact_identifier' not in result['items'][0]['flags']
    exact = get(identifier_client, '/api/papers', q=IEEE_DOI, view='top', k='5')
    assert exact['items'][0]['flags']['exact_identifier'] == 'doi'
    fallback = get(identifier_client, '/api/papers', q=HISTORIC_DOI, view='top', k='5')
    assert fallback['items'][0]['flags']['exact_identifier'] == 'number'


def test_ieee_doi_fallback_never_hijacks_doi_owned_by_filtered_out_paper(identifier_client):
    with closing(connect('search.sqlite')) as db:
        index.put_rows(db, [
            {'number': '5555555', 'data': {'articleTitle': 'Real DOI Owner', 'publicationYear': '2026', 'publicationNumber': '4',
             'doi': '10.1109/test.2026.5555556', 'articleContentType': 'Journals'}, 'abstract_state': 'complete', 'keywords_state': 'complete'},
            {'number': '5555556', 'data': {'articleTitle': 'Unrelated Empty DOI Row', 'publicationYear': '2026', 'publicationNumber': '81',
             'doi': '', 'articleContentType': 'Journals'}, 'abstract_state': 'complete', 'keywords_state': 'complete'},
        ])
        db.commit()
    filtered = get(identifier_client, '/api/papers', q='10.1109/test.2026.5555556', venue='81')
    assert filtered['total'] == 0 and filtered['items'] == []

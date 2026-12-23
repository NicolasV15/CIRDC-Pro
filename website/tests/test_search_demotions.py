import asyncio
import base64
import json
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from starlette.testclient import TestClient

from siftra.web import arxiv, cnki, index, ranking
from siftra.web.app import create_app
from siftra.web.resources import ResourceProviders
from siftra.web.settings import connect
from test_agent_clients import serve
from test_cnki_reader import cnki_catalog  # noqa: F401
from test_unified_search import FakeArxivCatalog
from test_web import website  # noqa: F401


NUMBERS = tuple(str(i) for i in range(9000001, 9000011))
DEMOTED = frozenset(NUMBERS[:6])
TITLE = 'CMOS Converter'


@pytest.fixture
def catalog(website):
    records = []
    for i, number in enumerate(NUMBERS):
        records.append({'number': number, 'data': {
            'articleTitle': TITLE if i == 5 else f'{TITLE} study {i}',
            'abstract': 'CMOS Converter and Power', 'publicationYear': '2026' if i < 6 else '2020',
            'publicationNumber': '82' if i == 8 else '81', 'articleContentType': 'Journals',
            'doi': '' if i == 0 else f'10.1234/demotion-{i}',
            'authors': [{'id': '8' if i == 9 else '9', 'preferredName': 'Test Author'}],
        }, 'abstract_state': 'pending' if i == 7 else 'complete', 'keywords_state': 'complete'})
    with closing(connect('search.sqlite')) as db:
        index.put_rows(db, records)
        db.execute("INSERT INTO venue_members VALUES ('Journals','80','81')")
        index.save_meta(db, phase='ready', authors_phase='ready', checked_at=index.now())
        db.commit()
    return website


def numbers(result):
    return [row['number'] for row in result['items']]


def pages(search, params):
    cursor = None
    for _ in range(30):
        result = search({**params, **({'cursor': cursor} if cursor else {})})
        yield result
        cursor = result['next_cursor']
        if cursor is None:
            return
    pytest.fail('Cursor did not terminate')


@pytest.mark.parametrize('sort', ['year', 'relevance'])
@pytest.mark.parametrize('policy', [frozenset(), DEMOTED, frozenset(NUMBERS)])
def test_single_source_keyset_tiers_and_totals(catalog, sort, policy):
    params = {'q': TITLE, 'sort': sort, 'limit': '5'}
    baseline = numbers(index.search({**params, 'limit': '100'}))
    tier = lambda number: int(number in policy and number != NUMBERS[5])
    results = list(pages(lambda p: index.search(p, demoted=policy, include_tier=True), params))
    found = [item for page in results for item in page['items']]
    assert [item['number'] for item in found] == sorted(baseline, key=tier)
    assert [item['_tier'] for item in found] == sorted(map(tier, baseline))
    assert all(page['total'] == len(NUMBERS) for page in results)
    assert [len(page['items']) for page in results] == [5, 5]
    assert index.search({**params, 'totals': 'only'}, demoted=policy)['total'] == len(NUMBERS)


def test_all_demoted_first_page_has_a_tier_one_cursor(catalog):
    params = {'q': 'CMOS', 'limit': 3}
    baseline = numbers(index.search({**params, 'limit': 100}))
    found = list(pages(lambda p: index.search(p, demoted=frozenset(NUMBERS), include_tier=True), params))
    assert [number for page in found for number in numbers(page)] == baseline
    assert json.loads(base64.urlsafe_b64decode(found[0]['next_cursor'] + '==='))['tier'] == 1
    assert all(item['_tier'] == 1 for page in found for item in page['items'])


@pytest.mark.parametrize('query,field,sort', [('', 'all', 'year'), (TITLE, 'title', 'year'),
                                             (TITLE, 'abstract', 'relevance'), (TITLE, 'all', 'relevance')])
def test_dense_demotions_keep_exact_title_and_keyset_boundaries(catalog, monkeypatch, query, field, sort):
    params = {'q': query, 'field': field, 'sort': sort, 'limit': '2', 'venue': '80'}
    baseline = numbers(index.search({**params, 'limit': 100}))
    original = index.connect
    sql = []

    def connect_traced(*args, **kwargs):
        db = original(*args, **kwargs)
        db.set_trace_callback(sql.append)
        return db

    monkeypatch.setattr(index, 'connect', connect_traced)
    policy = frozenset(baseline[:-1])
    results = list(pages(lambda p: index.search(p, demoted=policy), params))
    exact = {NUMBERS[5]} if query and field in ('all', 'title') else set()
    assert [number for page in results for number in numbers(page)] == sorted(
        baseline, key=lambda n: n in policy - exact)
    assert any('json_each(' in statement and 'NOT (' in statement for statement in sql)
    assert all('_tier' not in item for page in results for item in page['items'])
    assert all(page['total'] == len(baseline) for page in results)


@pytest.mark.parametrize('search', [index.search, ranking.top])
def test_filters_and_exact_identifiers(catalog, search):
    filters = {'q': TITLE, 'author_id': '9', 'venue_any': '80', 'kind': 'Journals', 'year_from': '2020',
               'year_to': '2026', 'abstract_state': 'complete', 'keywords_state': 'complete'}
    result = search(filters, demoted=DEMOTED, include_tier=True)
    assert result['total'] == 7
    assert set(numbers(result)[:2]) == {NUMBERS[5], NUMBERS[6]}
    assert [row['_tier'] for row in result['items']] == [0, 0, 1, 1, 1, 1, 1]
    for q, expected in [(NUMBERS[0], NUMBERS[0]), ('10.1234/demotion-1', NUMBERS[1]),
                        (f'10.1109/test.2026.{NUMBERS[0]}', NUMBERS[0])]:
        lookup = search({'q': q}, demoted=DEMOTED, include_tier=True)
        assert numbers(lookup) == [expected] and lookup['items'][0]['_tier'] == 0
    assert lookup['query']['match_reason'] == 'ieee_doi_number_fallback'


@pytest.mark.parametrize('query', ['', 'CMOS'])
def test_top_fills_normal_quota_before_demotions(catalog, query):
    params = {'q': query, 'k': 2, 'venue': '80'}
    normal = ranking.top(params, demoted=DEMOTED, include_tier=True)
    assert set(numbers(normal)).isdisjoint(DEMOTED)
    mixed = ranking.top({**params, 'k': 5}, demoted=DEMOTED, include_tier=True)
    assert [item['_tier'] for item in mixed['items']] == [0, 0, 0, 1, 1]
    assert normal['total'] == mixed['total'] == 9


def test_cache_and_cursor_signatures(catalog):
    params = {'q': TITLE, 'sort': 'year', 'limit': '2'}
    first = index.search(params, demoted=DEMOTED, demotion_token='first', include_tier=True)
    assert first['items'][0]['_tier'] == 0
    assert index.search(params, demoted=DEMOTED, demotion_token='first', include_tier=True)['cache_hit']
    public = index.search(params, demoted=DEMOTED, demotion_token='first')
    assert not public['cache_hit'] and '_tier' not in public['items'][0]
    other = index.search(params, demoted=frozenset(NUMBERS[5:]), demotion_token='second', include_tier=True)
    assert numbers(other) != numbers(first) and not other['cache_hit']
    with pytest.raises(ValueError, match='Invalid page cursor'):
        index.search({**params, 'cursor': first['next_cursor']}, demoted=DEMOTED,
                     demotion_token='second', include_tier=True)
    legacy = index.search(params)['next_cursor']
    decoded = json.loads(base64.urlsafe_b64decode(legacy + '==='))
    assert 'tier' not in decoded and index.search({**params, 'cursor': legacy})['items']
    assert index.search({**params, 'cursor': legacy}, include_tier=True)['items']


def test_optional_provider_policies_fail_open(catalog, monkeypatch):
    monkeypatch.delenv('SIFTRA_WEB_RESOURCE_PROVIDERS', raising=False)
    resources = ResourceProviders(catalog)
    assert resources.search_demotions() == ('', frozenset())

    class Broken:
        def search_demotions(self):
            raise RuntimeError('fixture unavailable')

    state = ['first', DEMOTED]
    resources.providers.extend([Broken(), object(), SimpleNamespace(search_demotions=lambda: tuple(state)),
                                SimpleNamespace(search_demotions=lambda: ('other', frozenset([NUMBERS[-1]])))])
    token, policy = resources.search_demotions()
    assert token and policy == DEMOTED | {NUMBERS[-1]}
    state[0] = 'second'
    changed = resources.search_demotions()
    assert changed == resources.search_demotions()
    assert changed[0] != token and changed[1] == policy


@pytest.fixture
def site(catalog, cnki_catalog, monkeypatch):
    old_arxiv = {'paper_id': 1, 'arxiv_id': '1201.00123', 'year': 2012, 'title': 'CMOS arXiv'}
    monkeypatch.setattr(arxiv, 'configured_catalog', lambda: FakeArxivCatalog([old_arxiv]))
    monkeypatch.setattr(cnki, 'Catalog', lambda _: cnki_catalog)
    monkeypatch.setenv('SIFTRA_CNKI_READER_CONFIG', 'test-only-profile')
    monkeypatch.delenv('SIFTRA_WEB_RESOURCE_PROVIDERS', raising=False)
    resources = ResourceProviders(catalog)
    provider = SimpleNamespace(search_demotions=lambda: ('revision', DEMOTED), routes=lambda: [], links=lambda _: {})
    resources.providers.append(provider)
    return create_app(catalog, resource_providers=resources, reader_auth='public'), provider


@pytest.mark.parametrize('sort,query', [('year', ''), ('relevance', 'CMOS')])
@pytest.mark.parametrize('policy', [frozenset(), DEMOTED, frozenset(NUMBERS)])
def test_unified_real_keyset_keeps_unconsumed_source_positions(site, sort, query, policy):
    app, provider = site
    provider.search_demotions = lambda: ('revision', policy)
    with TestClient(app) as client:
        def search(params):
            response = client.get('/api/search/unified', params=params)
            assert response.status_code == 200, response.text
            return response.json()

        results = list(pages(search, {'q': query, 'sort': sort, 'sources': 'ieee,arxiv,cnki', 'limit': 2}))
        found = [item for page in results for item in page['items']]
        assert {item['source'] for item in found} == {'ieee', 'arxiv', 'cnki'}
        assert all(page['total'] == len(found) for page in results)
        assert len(found) == len({(item['source'], item.get('number', item.get('paper_id'))) for item in found})
        assert all('_tier' not in item for item in found)
        tiers = [item.get('number') in policy for item in found]
        assert tiers == sorted(tiers)
        if sort == 'relevance':
            for source in ('ieee', 'arxiv', 'cnki'):
                ranks = [item['rrf_rank'] for item in found if item['source'] == source]
                assert ranks == list(range(1, len(ranks) + 1))


def test_unified_top_and_public_http_agent_mcp_strip_tiers(site):
    app, _ = site
    with TestClient(app) as client:
        for route in ('/api/papers', '/api/search/unified', '/api/agent/v1/papers', '/api/agent/v1/search'):
            result = client.get(route, params={'q': 'CMOS', 'view': 'top', 'k': 10})
            assert result.status_code == 200, result.text
            items = result.json()['items']
            tiers = [item.get('number') in DEMOTED for item in items]
            assert any(tiers) and tiers == sorted(tiers)
            assert all('_tier' not in item for item in items)
    with serve(app) as origin:
        async def exercise():
            async with httpx.AsyncClient(trust_env=False) as http, streamable_http_client(
                    origin + '/api/agent/v1/mcp', http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    for name in ('search_papers', 'search_unified'):
                        result = await session.call_tool(name, {'query': 'CMOS'})
                        assert not result.isError
                        items = result.structuredContent['items']
                        assert any(item.get('number') in DEMOTED for item in items)
                        assert all('_tier' not in item for item in items)
        asyncio.run(exercise())


def test_page_boundary_unranked_uses_row_value_avoiding_multi_index_or():
    from siftra.web.index import page_boundary
    clause, values = page_boundary(False, {'year': 2026, 'order_number': '000011409346', 'number': '11409346'})
    assert clause == '(d.year,d.order_number,d.number)<(?,?,?)'
    assert values == (2026, '000011409346', '11409346')

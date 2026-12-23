"""Tests for unified IEEE + arXiv search, Demo integration, and skill manifest."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from unittest.mock import Mock

import pymysql
import pytest
from starlette.testclient import TestClient

from siftra.web.unified_search import UnifiedSearchUnavailable, unified_search

SITE = Path(__file__).resolve().parents[1]


class FakeArxivCatalog:
    def __init__(self, items, fail=False):
        self.items = list(items)
        self.fail = fail
        self.calls = []

    def search(
        self,
        query,
        limit=20,
        cursor=None,
        *,
        field='all',
        sort='relevance',
        view='',
        k='20',
        terms='expand',
        category='',
        year_from='',
        year_to='',
        totals='',
    ):
        self.calls.append({'query': query, 'field': field, 'sort': sort, 'category': category, 'year_from': year_from, 'year_to': year_to})
        if self.fail:
            raise sqlite3.OperationalError('database is locked')
        offset = 0
        if cursor:
            import base64
            offset = json.loads(base64.urlsafe_b64decode(cursor + '===').decode())['offset']
        filtered = list(self.items)
        if category:
            wanted = {c.strip().lower() for c in category.split(',') if c.strip()}
            filtered = [it for it in filtered if wanted & {c.lower() for c in it.get('categories', [])}]
        if year_from:
            filtered = [it for it in filtered if (it.get('year') or 0) >= int(year_from)]
        if year_to:
            filtered = [it for it in filtered if (it.get('year') or 0) <= int(year_to)]
        if sort == 'year':
            filtered.sort(key=lambda it: (it.get('year') or 0, it.get('submitted_at') or '', it.get('arxiv_id') or ''), reverse=True)
        page = [] if totals == 'only' else filtered[offset:offset + limit]
        has_more = offset + limit < len(filtered) and view != 'top' and totals != 'only'
        import base64
        nxt = base64.urlsafe_b64encode(json.dumps({'q': 'sig', 'offset': offset + limit}).encode()).decode() if has_more else None
        return {
            'scope': 'metadata',
            'items': page,
            'total': None if totals == 'defer' else len(filtered),
            'total_exact': True,
            'partial': False,
            'next_cursor': nxt,
            'query': {'terms': terms, 'groups': []},
        }

    def with_submission_dates(self, items):
        return items


def make_fake_ieee(items, *, fail=False, calls=None):
    def search(params):
        if calls is not None:
            calls.append(dict(params))
        if fail:
            raise sqlite3.OperationalError('ieee busy')
        offset = int(params.get('cursor') or 0)
        limit = int(params.get('limit', 25))
        totals = params.get('totals', 'include')
        filtered = list(items)
        if params.get('venue_any'):
            wanted = set(params['venue_any'].split(','))
            filtered = [it for it in filtered if it.get('publication_number') in wanted]
        if params.get('year_from'):
            filtered = [it for it in filtered if (it.get('year') or 0) >= int(params['year_from'])]
        if params.get('year_to'):
            filtered = [it for it in filtered if (it.get('year') or 0) <= int(params['year_to'])]
        if params.get('sort') == 'year':
            filtered.sort(key=lambda it: (it.get('year') or 0, it.get('order_number') or '', it.get('number') or ''), reverse=True)
        page = [] if totals == 'only' else filtered[offset:offset + limit]
        nxt = str(offset + len(page)) if (offset + len(page) < len(filtered) and params.get('view') != 'top' and totals != 'only') else None
        return {
            'items': page,
            'total': None if totals == 'defer' else len(filtered),
            'total_exact': True,
            'next_cursor': nxt,
            'query': {'terms': params.get('terms', 'expand'), 'groups': []},
        }
    return search


SAMPLE_IEEE = [
    {'number': '101', 'title': 'IEEE A', 'year': 2026, 'order_number': '003', 'publication_number': '4'},
    {'number': '102', 'title': 'IEEE B', 'year': 2025, 'order_number': '002', 'publication_number': '4'},
    {'number': '103', 'title': 'IEEE C', 'year': 2024, 'order_number': '001', 'publication_number': '81'},
]
SAMPLE_ARXIV = [
    {'paper_id': 1, 'arxiv_id': '2611.00001', 'title': 'arXiv 1', 'year': 2026, 'submitted_at': '2026-11-12T10:00:00Z', 'categories': ['eess.SY']},
    {'paper_id': 2, 'arxiv_id': '2609.00002', 'title': 'arXiv 2', 'year': 2026, 'submitted_at': '2026-09-01T10:00:00Z', 'categories': ['cs.AR']},
    {'paper_id': 3, 'arxiv_id': '2505.00003', 'title': 'arXiv 3', 'year': 2025, 'submitted_at': '2025-05-05T10:00:00Z', 'categories': ['cs.AI']},
    {'paper_id': 4, 'arxiv_id': '2401.00004', 'title': 'arXiv 4', 'year': 2024, 'submitted_at': '2024-01-10T10:00:00Z', 'categories': ['eess.SY']},
]


def test_unified_rrf_pagination_has_no_duplicates_or_skips():
    ieee = make_fake_ieee(SAMPLE_IEEE)
    arxiv = FakeArxivCatalog(SAMPLE_ARXIV)
    seen = []
    cursor = None
    pages = 0
    while True:
        res = unified_search({'q': 'amplifier', 'sort': 'relevance', 'limit': '2', **({'cursor': cursor} if cursor else {})},
                             ieee_search=ieee, arxiv_catalog=arxiv)
        pages += 1
        assert res['total'] == 7
        assert res['partial'] is False
        assert res['selected_sources'] == ['ieee', 'arxiv']
        for it in res['items']:
            key = (it['source'], it.get('number') or it.get('arxiv_id'))
            seen.append(key)
        cursor = res['next_cursor']
        if not cursor:
            break
        assert pages < 10
    assert len(seen) == 7
    assert len(set(seen)) == 7
    # First page should interleave rank-1 from both sources.
    assert {seen[0][0], seen[1][0]} == {'ieee', 'arxiv'}


def test_unified_chronological_pagination_is_sorted_and_complete():
    ieee = make_fake_ieee(SAMPLE_IEEE)
    arxiv = FakeArxivCatalog(SAMPLE_ARXIV)
    items = []
    cursor = None
    while True:
        res = unified_search({'sort': 'year', 'limit': '3', **({'cursor': cursor} if cursor else {})},
                             ieee_search=ieee, arxiv_catalog=arxiv)
        items.extend(res['items'])
        cursor = res['next_cursor']
        if not cursor:
            break
    assert len(items) == 7
    years = [it['year'] for it in items]
    assert years == sorted(years, reverse=True)
    keys = [(it['source'], it.get('number') or it.get('arxiv_id')) for it in items]
    assert len(set(keys)) == 7


def test_source_specific_fields_and_filters_link_cleanly():
    ieee_calls = []
    ieee = make_fake_ieee(SAMPLE_IEEE, calls=ieee_calls)
    arxiv = FakeArxivCatalog(SAMPLE_ARXIV)

    res_kw = unified_search({'q': 'adc', 'field': 'keywords', 'venue_any': '4'}, ieee_search=ieee, arxiv_catalog=arxiv)
    assert res_kw['sources']['ieee']['status'] == 'ok'
    assert res_kw['sources']['arxiv']['status'] == 'skipped_field'
    assert res_kw['source_notes'] == [{'source': 'arxiv', 'code': 'field_not_supported', 'field': 'keywords'}]
    assert len(arxiv.calls) == 0
    assert all(it['source'] == 'ieee' for it in res_kw['items'])
    assert len(res_kw['items']) == 2

    res_cat = unified_search({'q': 'eess', 'field': 'categories', 'category': 'eess.SY'}, ieee_search=ieee, arxiv_catalog=arxiv)
    assert res_cat['sources']['ieee']['status'] == 'skipped_field'
    assert res_cat['sources']['arxiv']['status'] == 'ok'
    assert res_cat['source_notes'] == [{'source': 'ieee', 'code': 'field_not_supported', 'field': 'categories'}]
    assert all(it['source'] == 'arxiv' for it in res_cat['items'])
    assert len(res_cat['items']) == 2



def test_ieee_status_and_author_filters_reach_ieee_only():
    ieee_calls = []
    arxiv = FakeArxivCatalog(SAMPLE_ARXIV)
    params = {'abstract_state': 'pending', 'keywords_state': 'no_data', 'author_unidentified': '1'}
    unified_search(params, ieee_search=make_fake_ieee(SAMPLE_IEEE, calls=ieee_calls), arxiv_catalog=arxiv)
    assert {k: ieee_calls[0].get(k) for k in params} == params
    first = unified_search({'limit': '2'}, ieee_search=make_fake_ieee(SAMPLE_IEEE), arxiv_catalog=arxiv)
    with pytest.raises(ValueError):
        unified_search({**params, 'limit': '2', 'cursor': first['next_cursor']}, ieee_search=make_fake_ieee(SAMPLE_IEEE), arxiv_catalog=arxiv)


def test_body_search_keeps_the_ieee_fulltext_status():
    status = {'enabled': True, 'phase': 'ready', 'documents': 2}
    def ieee(params):
        return {'items': [{'number': '101', 'title': 'IEEE A', 'year': 2026}], 'total': 1, 'total_exact': True,
                'next_cursor': None, 'fulltext': status}
    res = unified_search({'q': 'adc', 'field': 'body'}, ieee_search=ieee, arxiv_catalog=FakeArxivCatalog(SAMPLE_ARXIV))
    assert res['fulltext'] == status
    assert 'fulltext' not in unified_search({'sources': 'arxiv'}, ieee_search=ieee, arxiv_catalog=FakeArxivCatalog(SAMPLE_ARXIV))

def test_partial_failure_isolates_broken_source_and_never_fabricates_zero():
    ieee = make_fake_ieee(SAMPLE_IEEE)
    broken_arxiv = FakeArxivCatalog(SAMPLE_ARXIV, fail=True)
    res = unified_search({'q': 'amplifier'}, ieee_search=ieee, arxiv_catalog=broken_arxiv)
    assert res['partial'] is True
    assert res['total'] is None
    assert res['total_exact'] is False
    assert res['sources']['ieee']['status'] == 'ok'
    assert res['sources']['ieee']['total'] == 3
    assert res['sources']['arxiv']['status'] == 'error'
    assert res['sources']['arxiv']['total'] is None
    assert len(res['items']) == 3

    with pytest.raises(UnifiedSearchUnavailable):
        unified_search({'q': 'amplifier'}, ieee_search=make_fake_ieee([], fail=True), arxiv_catalog=broken_arxiv)


@pytest.mark.parametrize('fallback', [False, True])
def test_arxiv_dates_unavailable_preserves_hits_and_year(fallback):
    hit = {'paper_id': 1, 'arxiv_id': '2611.00001', 'year': 2026, 'year_source': 'arxiv_identifier'}
    catalog = FakeArxivCatalog([hit])
    catalog.with_submission_dates = Mock(side_effect=pymysql.err.OperationalError('offline'))
    params = {'q': hit['arxiv_id'], 'category': 'cs.AI'} if fallback else {'q': 'oscillator'}
    result = unified_search(params, ieee_search=make_fake_ieee([]), arxiv_catalog=catalog)
    assert result['items'] == [{**hit, 'source': 'arxiv', 'submitted_at': None, 'submitted_at_source': None,
                                **({} if fallback else {'rrf_rank': 1})}]
    assert result['total'] == 1 and result['total_exact'] and not result['partial']
    assert result['sources']['arxiv']['status'] == 'ok'
    assert result['source_notes'] == [{'source': 'arxiv', 'code': 'submission_dates_unavailable'}]
    assert ('identifier_fallback' in result) == fallback
    skipped = unified_search({**params, 'include_dates': '0'}, ieee_search=make_fake_ieee([]), arxiv_catalog=catalog)
    assert skipped['source_notes'] == [] and 'submitted_at' not in skipped['items'][0]
    catalog.with_submission_dates.assert_called_once()


def test_arxiv_dates_query_failure_is_a_source_error():
    catalog = FakeArxivCatalog(SAMPLE_ARXIV)
    catalog.search = Mock(side_effect=pymysql.err.OperationalError('offline'))
    result = unified_search({'q': 'adc'}, ieee_search=make_fake_ieee(SAMPLE_IEEE), arxiv_catalog=catalog)
    assert result['partial'] and result['total'] is None and len(result['items']) == 3
    assert result['sources']['arxiv']['error'] == 'search_busy' and not result['source_notes']
    with pytest.raises(UnifiedSearchUnavailable):
        unified_search({'sources': 'arxiv', 'q': '2611.00001', 'category': 'cs.AI'},
                       ieee_search=make_fake_ieee([]), arxiv_catalog=catalog)
    assert catalog.search.call_count == 2


def test_invalid_inputs_and_tampered_cursor_rejected():
    ieee = make_fake_ieee(SAMPLE_IEEE)
    arxiv = FakeArxivCatalog(SAMPLE_ARXIV)
    for bad in [
        {'sources': 'pubmed'},
        {'field': 'unknown'},
        {'sort': 'random'},
        {'year_from': '2026', 'year_to': '2020'},
        {'cursor': 'not-a-valid-cursor'},
    ]:
        with pytest.raises(ValueError):
            unified_search(bad, ieee_search=ieee, arxiv_catalog=arxiv)


def test_offline_demo_unified_search_endpoint(tmp_path):
    sys.path.insert(0, str(SITE / 'tools'))
    import arxiv_demo
    db = arxiv_demo.prepare(tmp_path / 'demo.sqlite', rebuild=True)
    app = arxiv_demo.create_demo(db, state=tmp_path / 'state')
    client = TestClient(app)

    r = client.get('/api/search/unified?limit=15')
    assert r.status_code == 200
    body = r.json()
    assert body['demo'] is True
    assert body['sources']['ieee']['total'] == 3
    assert body['sources']['arxiv']['total'] == 43
    assert body['total'] == 46
    assert len(body['items']) == 15
    assert body['next_cursor']

    # Paginate through all 46 demo items without duplicates.
    seen = {(it['source'], it.get('number') or it.get('arxiv_id')) for it in body['items']}
    cursor = body['next_cursor']
    while cursor:
        nxt = client.get('/api/search/unified', params={'limit': 15, 'cursor': cursor})
        assert nxt.status_code == 200
        nb = nxt.json()
        for it in nb['items']:
            seen.add((it['source'], it.get('number') or it.get('arxiv_id')))
        cursor = nb['next_cursor']
    assert len(seen) == 46

    # Single-source and body-field guard in offline demo.
    only_ieee = client.get('/api/search/unified?sources=ieee').json()
    assert only_ieee['total'] == 3
    assert all(it['source'] == 'ieee' for it in only_ieee['items'])
    assert client.get('/api/search/unified?field=body&q=test').status_code == 409


def test_skill_manifest_checksums_match_disk():
    skill_dir = SITE / '.agents/skills/siftra-research'
    manifest = json.loads((skill_dir / 'version.json').read_text())
    assert manifest['version'] == '1.6.0'
    for name, info in manifest['files'].items():
        raw = (skill_dir / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == info['sha256'], name
        assert len(raw) == info['bytes'], name


def _decode_raw_cursor(token: str) -> dict:
    import base64
    padded = token + '=' * (-len(token) % 4)
    return json.loads(base64.urlsafe_b64decode(padded.encode('ascii')).decode('utf-8'))


def test_source_lifecycle_states_distinguish_exhausted_skipped_unconfigured_and_temporary_error():
    ieee = make_fake_ieee(SAMPLE_IEEE)
    arxiv = FakeArxivCatalog(SAMPLE_ARXIV)

    # First page leaves both sources non-exhausted ('ok').
    p1 = unified_search({'q': 'amp', 'limit': '2'}, ieee_search=ieee, arxiv_catalog=arxiv)
    assert p1['sources']['ieee']['status'] == 'ok'
    assert p1['sources']['ieee']['state'] == 'ok'
    assert p1['sources']['ieee']['exhausted'] is False
    assert p1['sources']['ieee']['partial'] is False
    assert p1['sources']['ieee']['retryable'] is False
    assert p1['sources']['arxiv']['state'] == 'ok'
    assert p1['sources']['arxiv']['exhausted'] is False

    # Single-page full fetch exhausts both sources while keeping status='ok'.
    full = unified_search({'q': 'amp', 'limit': '20'}, ieee_search=ieee, arxiv_catalog=arxiv)
    assert full['next_cursor'] is None
    for name in ('ieee', 'arxiv'):
        assert full['sources'][name]['status'] == 'ok'
        assert full['sources'][name]['state'] == 'exhausted'
        assert full['sources'][name]['exhausted'] is True
        assert full['sources'][name]['retryable'] is False

    # not_selected, skipped_field, and unconfigured must not be marked exhausted or keep paginating.
    only_ieee = unified_search({'sources': 'ieee', 'limit': '10'}, ieee_search=ieee, arxiv_catalog=arxiv)
    assert only_ieee['next_cursor'] is None
    assert only_ieee['sources']['arxiv']['status'] == 'not_selected'
    assert only_ieee['sources']['arxiv']['state'] == 'not_selected'
    assert only_ieee['sources']['arxiv']['exhausted'] is False
    assert only_ieee['sources']['arxiv']['retryable'] is False

    skipped = unified_search({'q': 'adc', 'field': 'keywords', 'limit': '10'}, ieee_search=ieee, arxiv_catalog=arxiv)
    assert skipped['next_cursor'] is None
    assert skipped['sources']['arxiv']['status'] == 'skipped_field'
    assert skipped['sources']['arxiv']['state'] == 'skipped_field'
    assert skipped['sources']['arxiv']['exhausted'] is False
    assert skipped['sources']['arxiv']['retryable'] is False

    unconfigured = unified_search({'limit': '10'}, ieee_search=ieee, arxiv_catalog=None)
    assert unconfigured['next_cursor'] is None
    assert unconfigured['sources']['arxiv']['status'] == 'unconfigured'
    assert unconfigured['sources']['arxiv']['state'] == 'unconfigured'
    assert unconfigured['sources']['arxiv']['exhausted'] is False
    assert unconfigured['sources']['arxiv']['retryable'] is False

    broken = unified_search({'limit': '10'}, ieee_search=ieee, arxiv_catalog=FakeArxivCatalog(SAMPLE_ARXIV, fail=True))
    assert broken['sources']['arxiv']['status'] == 'error'
    assert broken['sources']['arxiv']['state'] == 'temporary_error'
    assert broken['sources']['arxiv']['total'] is None
    assert broken['sources']['arxiv']['total_exact'] is False
    assert broken['sources']['arxiv']['exhausted'] is False
    assert broken['sources']['arxiv']['retryable'] is True


def test_failed_source_never_advances_or_fabricates_done_and_stops_when_healthy_exhausted():
    ieee = make_fake_ieee(SAMPLE_IEEE)
    broken_arxiv = FakeArxivCatalog(SAMPLE_ARXIV, fail=True)

    p1 = unified_search({'q': 'amp', 'limit': '2'}, ieee_search=ieee, arxiv_catalog=broken_arxiv)
    assert p1['partial'] is True
    assert p1['total'] is None
    assert p1['total_exact'] is False
    assert p1['next_cursor'] is not None
    assert p1['sources']['arxiv']['status'] == 'error'
    assert p1['sources']['arxiv']['state'] == 'temporary_error'
    assert p1['sources']['arxiv']['exhausted'] is False
    assert p1['sources']['arxiv']['retryable'] is True

    decoded = _decode_raw_cursor(p1['next_cursor'])
    assert decoded['ao'] == 0
    assert decoded['an'] == 0
    assert decoded['ad'] is False
    assert decoded['er'] == ['arxiv']

    # Page 2: IEEE exhausts while arXiv is still failing -> stays error/partial and stops paginating.
    p2 = unified_search({'q': 'amp', 'limit': '2', 'cursor': p1['next_cursor']}, ieee_search=ieee, arxiv_catalog=broken_arxiv)
    assert p2['partial'] is True
    assert p2['total'] is None
    assert p2['total_exact'] is False
    assert p2['next_cursor'] is None
    assert p2['sources']['ieee']['status'] == 'ok'
    assert p2['sources']['ieee']['state'] == 'exhausted'
    assert p2['sources']['ieee']['exhausted'] is True
    assert p2['sources']['arxiv']['status'] == 'error'
    assert p2['sources']['arxiv']['state'] == 'temporary_error'
    assert p2['sources']['arxiv']['total'] is None
    assert p2['sources']['arxiv']['total_exact'] is False
    assert p2['sources']['arxiv']['exhausted'] is False
    assert p2['sources']['arxiv']['retryable'] is True


def test_failed_source_recovers_mid_pagination_without_duplicates_or_omissions():
    ieee = make_fake_ieee(SAMPLE_IEEE)
    arxiv = FakeArxivCatalog(SAMPLE_ARXIV, fail=True)

    p1 = unified_search({'q': 'amp', 'limit': '2'}, ieee_search=ieee, arxiv_catalog=arxiv)
    assert p1['partial'] is True
    assert p1['next_cursor'] is not None
    seen = [(it['source'], it.get('number') or it.get('arxiv_id')) for it in p1['items']]

    # arXiv recovers before page 2 and must resume from offset 0.
    arxiv.fail = False
    p2 = unified_search({'q': 'amp', 'limit': '2', 'cursor': p1['next_cursor']}, ieee_search=ieee, arxiv_catalog=arxiv)
    assert p2['partial'] is False
    assert p2['total'] == 7
    assert p2['total_exact'] is True
    assert p2['sources']['arxiv']['status'] == 'ok'
    assert p2['sources']['arxiv']['recovered'] is True
    assert {'source': 'arxiv', 'code': 'source_recovered_mid_pagination'} in p2['source_notes']
    seen.extend((it['source'], it.get('number') or it.get('arxiv_id')) for it in p2['items'])

    cursor = p2['next_cursor']
    while cursor:
        nxt = unified_search({'q': 'amp', 'limit': '2', 'cursor': cursor}, ieee_search=ieee, arxiv_catalog=arxiv)
        assert nxt['partial'] is False
        assert 'recovered' not in nxt['sources']['arxiv']
        seen.extend((it['source'], it.get('number') or it.get('arxiv_id')) for it in nxt['items'])
        cursor = nxt['next_cursor']

    assert len(seen) == 7
    assert len(set(seen)) == 7


def test_legacy_cursor_without_er_and_invalid_er_validation():
    import base64

    ieee = make_fake_ieee(SAMPLE_IEEE)
    arxiv = FakeArxivCatalog(SAMPLE_ARXIV)
    p1 = unified_search({'q': 'amp', 'limit': '2'}, ieee_search=ieee, arxiv_catalog=arxiv)
    decoded = _decode_raw_cursor(p1['next_cursor'])
    assert 'er' not in decoded

    # Legacy cursor without 'er' continues cleanly.
    p2 = unified_search({'q': 'amp', 'limit': '2', 'cursor': p1['next_cursor']}, ieee_search=ieee, arxiv_catalog=arxiv)
    assert p2['partial'] is False
    assert len(p2['items']) == 2

    # Invalid 'er' payloads are rejected.
    for bad_er in ('arxiv', ['unknown'], [123]):
        bad_token = base64.urlsafe_b64encode(json.dumps({**decoded, 'er': bad_er}).encode('utf-8')).decode('ascii')
        with pytest.raises(ValueError, match='invalid_cursor'):
            unified_search({'q': 'amp', 'limit': '2', 'cursor': bad_token}, ieee_search=ieee, arxiv_catalog=arxiv)


def test_downstream_partial_propagates_across_sources_and_second_ieee_page():
    # IEEE reports downstream partial coverage.
    def partial_ieee(params):
        res = make_fake_ieee(SAMPLE_IEEE)(params)
        res['partial'] = True
        return res

    res = unified_search({'q': 'amp', 'limit': '10'}, ieee_search=partial_ieee, arxiv_catalog=FakeArxivCatalog(SAMPLE_ARXIV))
    assert res['partial'] is True
    assert res['total'] == 7
    assert res['total_exact'] is False
    assert res['sources']['ieee']['partial'] is True
    assert res['sources']['arxiv']['partial'] is False
    assert {'source': 'ieee', 'code': 'source_partial'} in res['source_notes']

    # arXiv reports downstream partial coverage.
    class PartialArxivCatalog(FakeArxivCatalog):
        def search(self, *args, **kwargs):
            out = super().search(*args, **kwargs)
            out['partial'] = True
            return out

    res_ax = unified_search({'q': 'amp', 'limit': '10'}, ieee_search=make_fake_ieee(SAMPLE_IEEE),
                            arxiv_catalog=PartialArxivCatalog(SAMPLE_ARXIV))
    assert res_ax['partial'] is True
    assert res_ax['total'] == 7
    assert res_ax['total_exact'] is False
    assert res_ax['sources']['arxiv']['partial'] is True
    assert {'source': 'arxiv', 'code': 'source_partial'} in res_ax['source_notes']

    # Secondary continuation page inside _fetch_ieee_window propagates partial=True.
    # Page 1 returns 2 items (with skip=1 only 1 unconsumed), triggering a second fetch where partial=True.
    calls = []

    def two_page_ieee(params):
        calls.append(dict(params))
        cursor = params.get('cursor')
        if cursor is None:
            return {
                'items': SAMPLE_IEEE[:2],
                'total': 3,
                'total_exact': True,
                'partial': False,
                'next_cursor': 'p2',
            }
        return {
            'items': SAMPLE_IEEE[2:],
            'total': None,
            'total_exact': False,
            'partial': True,
            'next_cursor': None,
        }

    # First page consumes 1 IEEE item (and 1 arXiv item), leaving skip=1 on IEEE's first page.
    first = unified_search({'q': 'amp', 'limit': '2'}, ieee_search=two_page_ieee, arxiv_catalog=FakeArxivCatalog(SAMPLE_ARXIV))
    assert first['partial'] is False
    # Next page has skip=1 on IEEE's 2-item page and needs 2 items, so it fetches second page ('p2') with partial=True.
    second = unified_search({'q': 'amp', 'limit': '2', 'cursor': first['next_cursor']},
                            ieee_search=two_page_ieee, arxiv_catalog=FakeArxivCatalog(SAMPLE_ARXIV))
    assert any(c.get('cursor') == 'p2' for c in calls)
    assert second['sources']['ieee']['partial'] is True
    assert second['partial'] is True
    assert second['total_exact'] is False
    assert {'source': 'ieee', 'code': 'source_partial'} in second['source_notes']


def test_exhausted_partial_source_preserves_partial_and_inexact_total_across_pages():
    import base64

    class PartialCnkiCatalog:
        def search(self, *args, **kwargs):
            return {
                'items': [{'paper_id': '901', 'cnki_id': 'CDFD:901.nh', 'title': 'CNKI Partial', 'year': 2026}],
                'total': 1,
                'total_exact': True,
                'partial': True,
                'next_cursor': None,
                'query': {'terms': 'expand', 'groups': []},
            }

    def single_partial_ieee(params):
        return {
            'items': [SAMPLE_IEEE[0]],
            'total': 1,
            'total_exact': True,
            'partial': True,
            'next_cursor': None,
            'query': {'terms': params.get('terms', 'expand'), 'groups': []},
        }

    # Page 1 pulls from IEEE (partial), CNKI (partial), and arXiv (exact, 4 items).
    # Page 1 exhausts IEEE and CNKI so pages 2+ enter both ieee_done and cnki_done branches.
    p1 = unified_search(
        {'q': 'amp', 'sort': 'relevance', 'limit': '3'},
        ieee_search=single_partial_ieee,
        arxiv_catalog=FakeArxivCatalog(SAMPLE_ARXIV),
        cnki_catalog=PartialCnkiCatalog(),
    )
    assert p1['partial'] is True
    assert p1['total_exact'] is False
    assert p1['sources']['ieee']['state'] == 'exhausted' and p1['sources']['ieee']['partial'] is True
    assert p1['sources']['cnki']['state'] == 'exhausted' and p1['sources']['cnki']['partial'] is True
    assert p1['next_cursor']
    decoded = _decode_raw_cursor(p1['next_cursor'])
    assert decoded['pt'] == ['ieee', 'cnki']

    # Invalid 'pt' cursor payloads are rejected.
    for bad_pt in ('ieee', ['unknown'], [123]):
        bad_token = base64.urlsafe_b64encode(json.dumps({**decoded, 'pt': bad_pt}).encode('utf-8')).decode('ascii')
        with pytest.raises(ValueError, match='invalid_cursor'):
            unified_search({'q': 'amp', 'limit': '3', 'cursor': bad_token},
                           ieee_search=single_partial_ieee, arxiv_catalog=FakeArxivCatalog(SAMPLE_ARXIV),
                           cnki_catalog=PartialCnkiCatalog())

    # Follow remaining pages until exhausted; done empty windows must inherit partial=True and total_exact=False.
    cursor = p1['next_cursor']
    pages = []
    while cursor:
        nxt = unified_search(
            {'q': 'amp', 'sort': 'relevance', 'limit': '2', 'cursor': cursor},
            ieee_search=single_partial_ieee,
            arxiv_catalog=FakeArxivCatalog(SAMPLE_ARXIV),
            cnki_catalog=PartialCnkiCatalog(),
        )
        pages.append(nxt)
        assert nxt['partial'] is True
        assert nxt['total_exact'] is False
        for src in ('ieee', 'cnki'):
            assert nxt['sources'][src]['state'] == 'exhausted'
            assert nxt['sources'][src]['partial'] is True
            assert nxt['sources'][src]['total_exact'] is False
            assert {'source': src, 'code': 'source_partial'} in nxt['source_notes']
        cursor = nxt['next_cursor']
    assert len(pages) >= 2

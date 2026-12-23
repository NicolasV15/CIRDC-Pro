"""Tests for local citation normalization and provider delegation."""
import pytest

from siftra.citation_source import count, fetch_citations, normalize_citation
from siftra.provider import UpstreamError


def test_count_parsing():
    assert count('12') == 12
    assert count(0) == 0
    assert count(True) is None
    assert count('abc') is None


def test_normalize_citation_sets_group():
    item, raw = normalize_citation(
        {'order': '1', 'id': 'c1', 'title': 'Citing Work', 'displayText': 'Citing Work, 2026'},
        'ieee',
        1,
    )
    assert item['group'] == 'ieee'
    assert item['title'] == 'Citing Work'
    assert raw['id'] == 'c1'


def test_fetch_citations_delegates_to_provider_and_rejects_missing_handler():
    class FakeProvider:
        def fetch_citations(self, number, page_size=100):
            return {'number': number, 'page_size': page_size, 'items': []}

    assert fetch_citations(FakeProvider(), '12345', page_size=25) == {
        'number': '12345', 'page_size': 25, 'items': []
    }
    with pytest.raises(UpstreamError) as err:
        fetch_citations(object(), '12345')
    assert err.value.code == 'provider_not_installed'

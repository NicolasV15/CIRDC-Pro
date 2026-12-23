"""Tests for local patent citation normalization and provider delegation."""
import pytest

from siftra.patent_citation_source import fetch_patent_citations, normalize_patent, publication_number
from siftra.provider import UpstreamError


def test_publication_number_normalization():
    assert publication_number('US-10,123,456-B2') == 'US10123456B2'
    assert publication_number('123456') is None


def test_normalize_patent_derives_google_patents_link():
    item = normalize_patent(
        {'order': '1', 'title': 'Low-Noise Amplifier', 'patentNumber': 'US11223344B1',
         'inventors': ['Alice', 'Bob'], 'assignee': 'Example Corp'},
        1,
    )
    assert item['publication_number'] == 'US11223344B1'
    assert item['country'] == 'US'
    assert item['target_url'] == 'https://patents.google.com/patent/US11223344B1/en'


def test_fetch_patent_citations_delegates_to_provider_and_rejects_missing_handler():
    class FakeProvider:
        def fetch_patent_citations(self, number, page_size=100):
            return {'number': number, 'page_size': page_size, 'items': []}

    assert fetch_patent_citations(FakeProvider(), '12345', page_size=20) == {
        'number': '12345', 'page_size': 20, 'items': []
    }
    with pytest.raises(UpstreamError) as err:
        fetch_patent_citations(object(), '12345')
    assert err.value.code == 'provider_not_installed'

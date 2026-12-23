"""Tests for local reference normalization and provider delegation."""
import pytest

from siftra.provider import UpstreamError
from siftra.reference_source import article_id, fetch_references, normalize_reference, plain


def test_article_id_validation():
    assert article_id('123456') == '123456'
    with pytest.raises(ValueError):
        article_id('abc')


def test_plain_strips_html_and_scripts():
    assert plain('<p>A <b>bold</b><script>x()</script> title</p>') == 'A bold title'


def test_normalize_reference_extracts_internal_target_or_scholar_fallback():
    item, raw = normalize_reference(
        {'order': '1', 'id': 'r1', 'title': 'A Paper', 'text': 'A Paper, 2025',
         'links': {'documentLink': '/document/98765/', 'doi': '10.1109/TEST.1'}},
        1,
    )
    assert item['target_number'] == '98765'
    assert item['target_url'] == '/papers/98765'
    assert raw['order'] == '1'

    external, _ = normalize_reference({'order': '2', 'title': 'External', 'text': 'External Ref'}, 2)
    assert external['target_kind'] == 'scholar'
    assert external['target_url'].startswith('https://scholar.google.com/scholar?')


def test_fetch_references_delegates_to_provider_and_rejects_missing_handler():
    class FakeProvider:
        def fetch_references(self, number, page_size=300):
            return {'number': number, 'page_size': page_size, 'items': []}

    assert fetch_references(FakeProvider(), '12345', page_size=50) == {
        'number': '12345', 'page_size': 50, 'items': []
    }
    with pytest.raises(UpstreamError) as err:
        fetch_references(object(), '12345')
    assert err.value.code == 'provider_not_installed'

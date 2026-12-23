"""Incoming paper citation normalization and provider-delegated fetching."""
from .provider import UpstreamError
from .reference_source import article_id, normalize_reference

GROUPS = ('ieee', 'nonIeee')
COUNTERS = {'ieee': 'ieeeCitationCount', 'nonIeee': 'nonIeeeCitationCount'}


def count(value):
    if isinstance(value, bool) or value is None or not str(value).isdigit():
        return None
    return int(value)


def normalize_citation(row, group, ordinal):
    if not isinstance(row, dict):
        raise UpstreamError('parse_failed', 'Invalid citing paper')
    item, _ = normalize_reference({**row, 'text': row.get('displayText') or row.get('text') or ''}, ordinal)
    item['group'] = group
    raw = {k: row[k] for k in ('order', 'id', 'title', 'displayText', 'text', 'links') if k in row}
    return item, raw


def fetch_citations(provider, number, page_size=100):
    number = article_id(number)
    if not 1 <= page_size <= 100:
        raise ValueError('Invalid citations page size')
    handler = getattr(provider, 'fetch_citations', None)
    if not callable(handler):
        raise UpstreamError(
            'provider_not_installed',
            'Active metadata provider does not implement citation fetching.',
        )
    return handler(number, page_size=page_size)

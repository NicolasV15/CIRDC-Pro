"""Incoming patent citation normalization and provider-delegated fetching."""
import re
from urllib.parse import urlencode, urlsplit

from .provider import UpstreamError
from .reference_source import article_id, plain


def publication_number(value):
    if not isinstance(value, str):
        return None
    normalized = re.sub(r'[\s,.-]', '', value).upper()
    return normalized if re.fullmatch(r'[A-Z]{2}[0-9]{4,15}(?:[A-Z][0-9]{0,2})?', normalized) else None


def normalize_patent(row, ordinal):
    if not isinstance(row, dict):
        raise UpstreamError('parse_failed', 'Invalid citing patent')
    if 'order' in row and str(row['order']) != str(ordinal):
        raise UpstreamError('coverage_incomplete', 'Patent sequence is missing or repeated')
    links = row.get('links') or {}
    if not isinstance(links, dict):
        raise UpstreamError('parse_failed', 'Patent links must be an object')
    number = next((n for v in [row.get('patentNumber'), row.get('publicationNumber'),
                               links.get('patentNumber'), links.get('publicationNumber')]
                   if (n := publication_number(v))), None)
    if not number:
        for value in [*links.values(), *row.values()]:
            if isinstance(value, str):
                try:
                    address = urlsplit(value)
                except ValueError:
                    continue
                match = re.fullmatch(r'/patent/([^/]+)(?:/[a-z]{2})?/?', address.path)
                if address.hostname == 'patents.google.com' and match:
                    number = publication_number(match[1])
                    if number:
                        break
    title = plain(row.get('title') or row.get('patentTitle'))
    text = plain(row.get('displayText') or row.get('text'))
    if not (title or text):
        raise UpstreamError('parse_failed', 'Patent has no citation text')
    inventors = row.get('inventors') or []
    if isinstance(inventors, str):
        inventors = inventors.split(';')
    if not isinstance(inventors, list):
        inventors = []
    assignee = row.get('assignee') or row.get('assignees')
    if isinstance(assignee, list):
        assignee = '; '.join(plain(v) for v in assignee if isinstance(v, str))
    if not isinstance(assignee, str):
        assignee = None
    return {'group': 'patent', 'order': ordinal, 'label': str(row.get('order', ordinal)),
            'source_id': str(row.get('id') or ''), 'title': title, 'text': text or title,
            'publication_number': number, 'country': number[:2] if number else None,
            'publication_date': plain(row.get('publicationDate') or row.get('grantDate') or row.get('patentDate')) or None,
            'inventors': [plain(v) for v in inventors if isinstance(v, str)],
            'assignee': plain(assignee) or None,
            'target_kind': 'patent' if number else 'patent_search',
            'target_url': ('https://patents.google.com/patent/' + number + '/en' if number else
                           'https://patents.google.com/?' + urlencode({'q': title or text}))}


def fetch_patent_citations(provider, number, page_size=100):
    number = article_id(number)
    if not 1 <= page_size <= 100:
        raise ValueError('Invalid patent citations page size')
    handler = getattr(provider, 'fetch_patent_citations', None)
    if not callable(handler):
        raise UpstreamError(
            'provider_not_installed',
            'Active metadata provider does not implement patent citation fetching.',
        )
    return handler(number, page_size=page_size)

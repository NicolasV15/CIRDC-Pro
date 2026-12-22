"""Reference normalization helpers and provider-delegated reference fetching."""
import re
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit

from .provider import UpstreamError


def article_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,64}', value):
        raise ValueError('Invalid article number')
    return value


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1
        elif tag in ('br', 'p', 'div'):
            self.parts.append(' ')

    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain(value):
    parser = _Text()
    parser.feed(str(value or ''))
    return ' '.join(''.join(parser.parts).split())


def normalize_reference(row, ordinal):
    if not isinstance(row, dict) or str(row.get('order')) != str(ordinal):
        raise UpstreamError('coverage_incomplete', 'Reference sequence is missing or repeated')
    links = row.get('links') or {}
    if not isinstance(links, dict):
        raise UpstreamError('parse_failed', 'Reference links must be an object')
    target = str(links.get('articleNumber') or '')
    if not re.fullmatch(r'[0-9]{1,64}', target):
        target = None
        link = links.get('documentLink')
        if isinstance(link, str):
            url = urlsplit(link)
            match = re.fullmatch(r'/document/([0-9]{1,64})/?', url.path)
            if match and (not url.netloc or url.hostname == 'ieeexplore.ieee.org'):
                target = match[1]
    title, text = plain(row.get('title')), plain(row.get('text'))
    if not (title or text):
        raise UpstreamError('parse_failed', 'Reference has no citation text')
    doi = str(links.get('doi') or '').strip() or None
    item = {'order': ordinal, 'label': str(row['order']), 'source_id': str(row.get('id') or ''),
            'text': text or title, 'title': title, 'target_number': target, 'doi': doi,
            'target_kind': 'paper' if target else 'scholar'}
    item['target_url'] = ('/papers/' + target if target else
                          'https://scholar.google.com/scholar?' + urlencode({'q': doi or title or text}))
    raw = {key: row[key] for key in ('order', 'id', 'text', 'title', 'links', 'refType') if key in row}
    return item, raw


def fetch_references(provider, number, page_size=300):
    number = article_id(number)
    if not 1 <= page_size <= 300:
        raise ValueError('Invalid references page size')
    handler = getattr(provider, 'fetch_references', None)
    if not callable(handler):
        raise UpstreamError(
            'provider_not_installed',
            'Active metadata provider does not implement reference fetching.',
        )
    return handler(number, page_size=page_size)

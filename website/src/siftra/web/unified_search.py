"""Unified IEEE, arXiv and optional CNKI search with deterministic RRF/chronological merging."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
import json
import re

import pymysql
import sqlite3
from typing import Any, Callable

from . import arxiv, cnki
from .query import article_number, ieee_doi_fallback_target, normalize_doi, strip_identifier_wrappers

VALID_SOURCES = ('ieee', 'arxiv', 'cnki')
VALID_FIELDS = ('all', 'title', 'authors', 'abstract', 'keywords', 'body', 'categories', 'advisor', 'institution', 'major', 'clc')
IEEE_FIELDS = {'all', 'title', 'authors', 'abstract', 'keywords', 'body'}
ARXIV_FIELDS = {'all', 'title', 'authors', 'abstract', 'categories'}
VALID_SORTS = ('relevance', 'year', 'cited', 'downloads')
VALID_VIEWS = ('', 'all', 'top')
VALID_TERMS = ('', 'expand', 'exact')
VALID_TOTALS = ('', 'include', 'defer', 'only')
VALID_TOP_K = {10, 20, 50, 100}
IEEE_FILTER_KEYS = ('venue', 'venue_any', 'venue_tags', 'kind', 'publication', 'author_id', 'author_source',
                    'author_unidentified', 'abstract_state', 'keywords_state')
CNKI_FIELDS = {'all', 'title', 'authors', 'abstract', 'keywords', 'body', 'advisor', 'institution', 'major', 'clc'}
CNKI_FILTER_KEYS = ('degree', 'institution', 'advisor', 'major', 'clc', 'has_fulltext',
                    'cnki_flag', 'fund_filter', 'special_topic', 'inst_tiers', 'inst_any', 'ic_tracks')
RRF_K = 60


class UnifiedSearchUnavailable(RuntimeError):
    """Raised when every active search source fails to answer."""


def parse_sources(raw: str | None) -> list[str]:
    if raw is None or not str(raw).strip():
        return ['ieee', 'arxiv']
    parts = [part.strip().lower() for part in str(raw).split(',') if part.strip()]
    if not parts:
        raise ValueError('sources_required')
    selected: list[str] = []
    for part in parts:
        if part not in VALID_SOURCES:
            raise ValueError('invalid_source')
        if part not in selected:
            selected.append(part)
    return selected


def _encode_cursor(payload: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload, separators=(',', ':')).encode('utf-8')).decode('ascii')


def _decode_cursor(token: str, expected_fingerprint: str) -> dict[str, Any]:
    if not token or len(token) > 4096:
        raise ValueError('invalid_cursor')
    try:
        padded = token + '=' * (-len(token) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode('ascii')).decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        raise ValueError('invalid_cursor') from None
    if not isinstance(data, dict) or data.get('q') != expected_fingerprint:
        raise ValueError('invalid_cursor')
    return data


def _fingerprint(params: dict[str, Any], selected_sources: list[str], field: str, sort: str, view: str, top_k: int,
                 demotion_token: str = '') -> str:
    key = {
        'sources': selected_sources,
        'q': str(params.get('q') or '').strip(),
        'field': field,
        'sort': sort,
        'view': view,
        'k': top_k if view == 'top' else None,
        'terms': str(params.get('terms') or 'expand'),
        'year_from': str(params.get('year_from') or ''),
        'year_to': str(params.get('year_to') or ''),
        'category': str(params.get('category') or ''),
        'include_dates': str(params.get('include_dates', '1')),
        **{name: str(params.get(name) or '') for name in IEEE_FILTER_KEYS},
        **({'cnki': {name: str(params.get(name) or '') for name in CNKI_FILTER_KEYS}} if 'cnki' in selected_sources else {}),
    }
    if demotion_token and 'ieee' in selected_sources and field in IEEE_FIELDS - {'body'}:
        key['demotion_token'] = demotion_token
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode('utf-8')).hexdigest()[:24]


def _item_year(item: dict[str, Any]) -> int:
    value = item.get('year')
    try:
        return int(value) if value is not None and str(value).strip() != '' else 0
    except (TypeError, ValueError):
        return 0


def _chronological_key(source: str, item: dict[str, Any]) -> tuple[int, str, int, str]:
    year = _item_year(item)
    if source == 'arxiv':
        submitted = str(item.get('submitted_at') or '')
        date_key = submitted[:10] if len(submitted) >= 10 else f'{year:04d}-00-00'
        tie_id = str(item.get('arxiv_id') or item.get('paper_id') or '')
        source_tie = 0
    elif source == 'cnki':
        return (year, f'{year:04d}-00-00', -1, str(item.get('paper_id') or '').zfill(20))
    else:
        # IEEE records have publication year and order_number; keep deterministic order within a year.
        order_num = str(item.get('order_number') or '')
        date_key = f'{year:04d}-00-00'
        tie_id = order_num or str(item.get('number') or '')
        source_tie = 1
    return (year, date_key, source_tie, tie_id)


def _fetch_ieee_window(
    ieee_search: Callable[[dict[str, Any]], dict[str, Any]],
    base_params: dict[str, Any],
    cursor: str | None,
    skip: int,
    need: int,
    totals_mode: str,
) -> dict[str, Any]:
    """Fetch up to `need` unconsumed IEEE items starting at `(cursor, skip)`."""
    page_limit = max(need, min(100, need + skip))
    first_params = {**base_params, 'limit': str(page_limit), 'totals': totals_mode}
    if cursor:
        first_params['cursor'] = cursor
    first = ieee_search(first_params)
    first_items = list(first.get('items') or [])
    # Totals-only responses have no page to validate an intra-page skip against.
    if totals_mode != 'only' and skip > len(first_items):
        raise ValueError('invalid_cursor')
    unconsumed = first_items[skip:]
    # Track exact page boundaries so cursor advancement never duplicates or skips.
    entries: list[tuple[dict[str, Any], str | None, int, bool]] = []
    for idx, item in enumerate(unconsumed[:need]):
        pos_in_page = skip + idx + 1
        if pos_in_page < len(first_items):
            entries.append((item, cursor, pos_in_page, False))
        else:
            nxt = first.get('next_cursor')
            entries.append((item, nxt, 0, nxt is None))

    second_cursor = first.get('next_cursor')
    has_more_after_first = len(unconsumed) > need or second_cursor is not None
    partial = bool(first.get('partial', False))
    if len(entries) < need and second_cursor and totals_mode != 'only':
        remaining = need - len(entries)
        second_params = {**base_params, 'limit': str(max(remaining, need)), 'totals': 'defer', 'cursor': second_cursor}
        second = ieee_search(second_params)
        partial = partial or bool(second.get('partial', False))
        second_items = list(second.get('items') or [])
        for idx, item in enumerate(second_items[:remaining]):
            pos_in_page = idx + 1
            if pos_in_page < len(second_items):
                entries.append((item, second_cursor, pos_in_page, False))
            else:
                nxt = second.get('next_cursor')
                entries.append((item, nxt, 0, nxt is None))
        has_more_after_second = len(second_items) > remaining or second.get('next_cursor') is not None
    else:
        has_more_after_second = has_more_after_first

    return {
        'entries': entries,
        'total': first.get('total'),
        'total_exact': bool(first.get('total_exact', first.get('total') is not None)),
        'partial': partial,
        'has_more': has_more_after_second if len(entries) == need else False,
        'query': first.get('query'),
        'fulltext': first.get('fulltext'),
    }


def _arxiv_items(
    catalog: Any,
    result: dict[str, Any],
    include_dates: bool,
    source_notes: list[dict[str, str]],
) -> list[dict[str, Any]]:
    """Enrich SQLite hits without making them depend on the metadata database."""
    items = list(result.get('items') or [])
    if not include_dates or not items or not hasattr(catalog, 'with_submission_dates'):
        return items
    try:
        return list(catalog.with_submission_dates(items))
    except pymysql.MySQLError:
        source_notes.append({'source': 'arxiv', 'code': 'submission_dates_unavailable'})
        return [
            {**item, 'submitted_at': None, 'submitted_at_source': None}
            for item in items
        ]


def _fetch_arxiv_window(
    arxiv_catalog: Any,
    query: str,
    field: str,
    sort: str,
    view: str,
    top_k: int,
    terms: str,
    category: str,
    year_from: str,
    year_to: str,
    totals_mode: str,
    include_dates: bool,
    source_notes: list[dict[str, str]],
    offset: int,
    need: int,
) -> dict[str, Any]:
    arxiv_totals = 'only' if totals_mode == 'only' else 'defer' if totals_mode == 'defer' else ''
    arxiv_view = 'top' if view == 'top' else ''
    cursor = None
    if offset > 0:
        if hasattr(arxiv_catalog, 'offset_cursor'):
            cursor = arxiv_catalog.offset_cursor(
                query,
                offset,
                field=field,
                sort=sort,
                view=arxiv_view,
                k=str(top_k),
                terms=terms or 'expand',
                category=category,
                year_from=year_from,
                year_to=year_to,
            )
        else:
            # Fallback for custom/mock catalogs without offset_cursor().
            probe = arxiv_catalog.search(
                query,
                limit=1,
                cursor=None,
                field=field,
                sort=sort,
                view='',
                k=str(top_k),
                terms=terms or 'expand',
                category=category,
                year_from=year_from,
                year_to=year_to,
                totals='defer',
            )
            if probe.get('next_cursor'):
                raw = json.loads(base64.urlsafe_b64decode(probe['next_cursor'] + '===').decode('utf-8'))
                raw['offset'] = offset
                cursor = base64.urlsafe_b64encode(json.dumps(raw).encode('utf-8')).decode('ascii')
            else:
                return {'entries': [], 'total': 0 if arxiv_totals != 'defer' else None, 'total_exact': True, 'partial': False, 'has_more': False}

    result = arxiv_catalog.search(
        query,
        limit=need,
        cursor=cursor,
        field=field,
        sort=sort,
        view=arxiv_view,
        k=str(top_k),
        terms=terms or 'expand',
        category=category,
        year_from=year_from,
        year_to=year_to,
        totals=arxiv_totals,
    )
    items = _arxiv_items(arxiv_catalog, result, include_dates, source_notes)
    entries = [(item, offset + idx + 1) for idx, item in enumerate(items[:need])]
    return {
        'entries': entries,
        'total': result.get('total'),
        'total_exact': bool(result.get('total_exact', result.get('total') is not None)),
        'partial': bool(result.get('partial', False)),
        'has_more': result.get('next_cursor') is not None,
        'query': result.get('query'),
    }


@lru_cache(maxsize=1)
def _english_concept_matcher():
    from .cnki import CONCEPTS
    translations = {form: next((f for f in concept['forms'] if f.isascii()), form)
                    for concept in CONCEPTS for form in concept['forms'] if not form.isascii()}
    # Quoted text is literal. Longest phrases win over their shorter concepts.
    pattern = re.compile(r'"[^"]*"|“[^”]*”|' + '|'.join(re.escape(f) for f in sorted(translations, key=len, reverse=True)))
    return pattern, translations


def _english_concepts(query: str) -> str:
    """Translate known Chinese IC concepts for the English indexes in a mixed query."""
    pattern, translations = _english_concept_matcher()
    return pattern.sub(lambda m: translations.get(m[0], m[0]), query)


def _fetch_cnki_window(catalog, params, query, field, sort, view, top_k, terms, low, high, totals_mode, cursor, skip, need):
    if high is not None and high < 1950:
        return {'entries': [], 'total': None if totals_mode == 'defer' else 0, 'total_exact': True, 'partial': False, 'has_more': False}
    def search(values):
        return catalog.search(query, limit=int(values['limit']), cursor=values.get('cursor'),
            field='author' if field == 'authors' else field, sort=sort, view='top' if view == 'top' else '',
            k=str(top_k), terms=terms, year_from=str(max(low, 1950)) if low is not None else '',
            year_to=str(high) if high is not None else '',
            totals='' if values['totals'] == 'include' else values['totals'],
            **{key: str(params.get(key) or '') for key in CNKI_FILTER_KEYS})
    # Native cursor plus an intra-page position preserves the catalog's query signature.
    return _fetch_ieee_window(search, {}, cursor, skip, need, totals_mode)


def _identifier_targets(query, field):
    cleaned = strip_identifier_wrappers(query)
    if not cleaned or (field == 'authors' and cleaned.isdigit()):
        return None, None, {}
    doi = normalize_doi(query)
    number = article_number(query, allow_bare=field != 'authors')
    targets = {}
    try:
        identifier, version = arxiv.resolve(query)
        targets['arxiv'] = identifier + (f'v{version}' if version else '')
    except ValueError:
        pass
    try:
        identifier, filename = cnki.resolve(query)
        targets['cnki'] = identifier or filename.lower()
    except ValueError:
        pass
    if doi:
        return 'doi', doi, targets
    if number:
        return 'number', number, targets
    if 'arxiv' in targets:
        return 'arxiv_id', targets['arxiv'], targets
    if 'cnki' in targets:
        return 'cnki_id', targets['cnki'], targets
    return None, None, targets


def _verified_ieee_items(result, kind, normalized):
    explanation = result.get('query') or {}
    items = result.get('items') or []
    if kind == 'number' and explanation.get('number') == normalized:
        return [item for item in items if str(item.get('number')) == normalized]
    if kind != 'doi' or explanation.get('doi') != normalized:
        return []
    if explanation.get('match_reason') == 'ieee_doi_number_fallback':
        target = ieee_doi_fallback_target(normalized)
        if not target or explanation.get('fallback_number') != target[0]:
            return []
        number, year = target
        return [item for item in items if str(item.get('number')) == number and item.get('doi') == ''
                and (year is None or abs(_item_year(item) - year) <= 1)]
    return [item for item in items if normalize_doi(item.get('doi')) == normalized]


def _identifier_fallback(params, query, field, terms, selected, include_dates, ieee_search, arxiv_catalog, cnki_catalog,
                         source_notes):
    kind, normalized, targets = _identifier_targets(query, field)
    if not kind:
        return [], {}, None, None
    filters = [key for key in ('year_from', 'year_to', *IEEE_FILTER_KEYS, 'category', *CNKI_FILTER_KEYS)
               if str(params.get(key) or '').strip()]
    options = {'field': 'all', 'sort': 'relevance', 'terms': terms or 'expand'}
    matches = {}
    items = []
    explanation = None
    match_reason = None
    for source, catalog in (('ieee', None), ('arxiv', arxiv_catalog), ('cnki', cnki_catalog)):
        if source in selected and field == 'all' and not filters:
            continue
        try:
            if source == 'ieee':
                if kind not in ('doi', 'number') or (kind == 'doi' and targets and source not in selected):
                    continue
                result = ieee_search({'q': query, **options, 'view': 'all', 'limit': '5', 'totals': 'include'})
                found = _verified_ieee_items(result, kind, normalized)
            else:
                if catalog is None or source not in targets:
                    continue
                result = catalog.search(query, limit=5, view='', totals='', **options)
                if source == 'arxiv':
                    found = _arxiv_items(catalog, result, include_dates, source_notes)
                else:
                    found = result.get('items') or []
        except (sqlite3.Error, OSError, RuntimeError, pymysql.MySQLError):
            # The regular search retains its source status if this optional probe fails.
            continue
        if not found:
            continue
        matches[source] = len(found)
        items.extend({**item, 'source': source} for item in found)
        explanation = explanation or result.get('query')
        if source == 'ieee' and (result.get('query') or {}).get('match_reason') == 'ieee_doi_number_fallback':
            match_reason = 'ieee_doi_number_fallback'
    if not items:
        return [], {}, None, None

    unselected = [source for source in matches if source not in selected]
    fields = {'ieee': IEEE_FIELDS, 'arxiv': ARXIV_FIELDS, 'cnki': CNKI_FIELDS}
    bypassed_field = field if field != 'all' and any(
        source in selected or field not in fields[source] for source in matches) else None
    reasons = [reason for reason, applies in (
        ('source_unselected', unselected), ('field_bypassed', bypassed_field), ('filters_bypassed', filters),
        ('ieee_doi_number_fallback', match_reason),
    ) if applies]
    return items, matches, explanation, {
        'kind': kind,
        'normalized': normalized,
        'reasons': reasons,
        'bypassed_filters': filters,
        'bypassed_field': bypassed_field,
        'matched_sources': list(matches),
        'unselected_sources': unselected,
        'match_reason': match_reason,
    }


def unified_search(
    params: dict[str, Any],
    *,
    ieee_search: Callable[[dict[str, Any]], dict[str, Any]],
    arxiv_catalog: Any | None,
    cnki_catalog: Any | None = None,
    demotion_token: str = '',
) -> dict[str, Any]:
    """Execute a unified search across the selected configured catalogs."""
    selected = parse_sources(params.get('sources') or params.get('source'))
    if not params.get('sources') and not params.get('source') and cnki_catalog is not None:
        selected.append('cnki')
    if cnki_catalog is None:
        selected = [name for name in selected if name != 'cnki'] or ['ieee', 'arxiv']
    query = str(params.get('q') or '').strip()
    field = str(params.get('field') or 'all').strip().lower()
    if field not in VALID_FIELDS:
        raise ValueError('invalid_field')
    max_len = 600 if field == 'body' else 200
    if len(query) > max_len:
        raise ValueError('query_too_long')

    view = str(params.get('view') or 'all').strip().lower()
    if view not in VALID_VIEWS:
        raise ValueError('invalid_view')
    normalized_view = 'top' if view == 'top' else 'all'

    raw_k = str(params.get('k') or '20').strip()
    try:
        top_k = int(raw_k)
    except ValueError:
        raise ValueError('invalid_top_k') from None
    if top_k not in VALID_TOP_K:
        raise ValueError('invalid_top_k')

    raw_sort = str(params.get('sort') or '').strip().lower()
    if raw_sort and raw_sort not in VALID_SORTS:
        raise ValueError('invalid_sort')
    sort = raw_sort or ('relevance' if query else 'year')
    if normalized_view == 'top':
        sort = 'relevance'

    metric_field = {'cited': 'quote_count', 'downloads': 'download_count'}.get(sort)
    downstream_sort = 'year' if metric_field else sort

    terms = str(params.get('terms') or 'expand').strip().lower()
    if terms not in VALID_TERMS:
        raise ValueError('invalid_terms')

    totals_mode = str(params.get('totals') or 'include').strip().lower()
    if totals_mode not in VALID_TOTALS:
        raise ValueError('invalid_totals')
    if totals_mode == '':
        totals_mode = 'include'

    include_dates_raw = str(params.get('include_dates', '1')).strip()
    if include_dates_raw not in ('0', '1'):
        raise ValueError('invalid_include_dates')
    include_dates = include_dates_raw == '1'

    try:
        limit = int(params.get('limit', 25))
    except (TypeError, ValueError):
        raise ValueError('invalid_limit') from None
    if not 1 <= limit <= 100:
        raise ValueError('invalid_limit')
    if normalized_view == 'top':
        limit = top_k

    year_from = str(params.get('year_from') or '').strip()
    year_to = str(params.get('year_to') or '').strip()
    low = int(year_from) if year_from else None
    high = int(year_to) if year_to else None
    if any(v is not None and not 1800 <= v <= 2200 for v in (low, high)):
        raise ValueError('invalid_year_range')
    if low is not None and high is not None and low > high:
        raise ValueError('invalid_year_range')

    category = str(params.get('category') or '').strip()
    english_query = _english_concepts(query) if 'cnki' in selected and field in {'all', 'title', 'abstract', 'keywords', 'body'} and terms != 'exact' else query
    fingerprint = _fingerprint(params, selected, field, sort, normalized_view, top_k, demotion_token)

    cursor_state: dict[str, Any] = {
        'ieee_cursor': None,
        'ieee_skip': 0,
        'ieee_consumed': 0,
        'ieee_done': False,
        'cnki_cursor': None, 'cnki_skip': 0, 'cnki_consumed': 0, 'cnki_done': False,
        'arxiv_offset': 0,
        'arxiv_consumed': 0,
        'arxiv_done': False,
        'errored_sources': [],
        'partial_sources': [],
    }
    raw_cursor = params.get('cursor')
    if raw_cursor:
        decoded = _decode_cursor(str(raw_cursor), fingerprint)
        raw_errored = decoded.get('er', [])
        if raw_errored is None:
            raw_errored = []
        if not isinstance(raw_errored, list) or any(
            not isinstance(name, str) or name not in VALID_SOURCES for name in raw_errored
        ):
            raise ValueError('invalid_cursor')
        raw_partial = decoded.get('pt', [])
        if raw_partial is None:
            raw_partial = []
        if not isinstance(raw_partial, list) or any(
            not isinstance(name, str) or name not in VALID_SOURCES for name in raw_partial
        ):
            raise ValueError('invalid_cursor')
        cursor_state.update({
            'ieee_cursor': decoded.get('ic'),
            'ieee_skip': int(decoded.get('is', 0)),
            'ieee_consumed': int(decoded.get('in', 0)),
            'ieee_done': bool(decoded.get('id', False)),
            'cnki_cursor': decoded.get('cc'), 'cnki_skip': int(decoded.get('cs', 0)),
            'cnki_consumed': int(decoded.get('cn', 0)), 'cnki_done': bool(decoded.get('cd', False)),
            'arxiv_offset': int(decoded.get('ao', 0)),
            'arxiv_consumed': int(decoded.get('an', 0)),
            'arxiv_done': bool(decoded.get('ad', False)),
            'errored_sources': list(dict.fromkeys(raw_errored)),
            'partial_sources': list(dict.fromkeys(raw_partial)),
        })
        if any(cursor_state[key] < 0 for key in ('ieee_skip', 'arxiv_offset', 'cnki_skip', 'cnki_consumed', 'ieee_consumed', 'arxiv_consumed')):
            raise ValueError('invalid_cursor')

    def _source_defaults(enabled: bool, is_selected: bool) -> dict[str, Any]:
        return {
            'enabled': enabled,
            'selected': is_selected,
            'status': 'not_selected',
            'state': 'not_selected',
            'total': None,
            'total_exact': False,
            'exhausted': False,
            'partial': False,
            'retryable': False,
        }

    source_notes: list[dict[str, str]] = []
    sources_info: dict[str, dict[str, Any]] = {
        'ieee': _source_defaults(True, 'ieee' in selected),
        'arxiv': _source_defaults(arxiv_catalog is not None, 'arxiv' in selected),
    }

    if cnki_catalog is not None:
        sources_info['cnki'] = _source_defaults(True, 'cnki' in selected)
    run_cnki = 'cnki' in selected
    if run_cnki and field not in CNKI_FIELDS:
        run_cnki = False
        sources_info['cnki'].update({'status': 'skipped_field', 'state': 'skipped_field'})
        source_notes.append({'source': 'cnki', 'code': 'field_not_supported', 'field': field})

    run_ieee = 'ieee' in selected
    run_arxiv = 'arxiv' in selected

    if run_ieee and field not in IEEE_FIELDS:
        run_ieee = False
        sources_info['ieee'].update({'status': 'skipped_field', 'state': 'skipped_field'})
        source_notes.append({'source': 'ieee', 'code': 'field_not_supported', 'field': field})

    if run_arxiv and arxiv_catalog is None:
        run_arxiv = False
        sources_info['arxiv'].update({'status': 'unconfigured', 'state': 'unconfigured'})
        source_notes.append({'source': 'arxiv', 'code': 'source_unconfigured'})
    elif run_arxiv and field not in ARXIV_FIELDS:
        run_arxiv = False
        sources_info['arxiv'].update({'status': 'skipped_field', 'state': 'skipped_field'})
        source_notes.append({'source': 'arxiv', 'code': 'field_not_supported', 'field': field})

    ieee_window: dict[str, Any] | None = None
    arxiv_window: dict[str, Any] | None = None
    errors: dict[str, str] = {}
    attempted = 0

    def _mark_temporary_error(name: str) -> None:
        errors[name] = 'search_busy'
        sources_info[name].update({
            'status': 'error',
            'state': 'temporary_error',
            'error': 'search_busy',
            'total': None,
            'total_exact': False,
            'exhausted': False,
            'partial': False,
            'retryable': True,
        })

    def _mark_ok(name: str, window: dict[str, Any]) -> None:
        is_partial = bool(window.get('partial', False))
        sources_info[name].update({
            'status': 'ok',
            'state': 'ok',
            'total': window['total'],
            'total_exact': bool(window['total_exact']) and not is_partial,
            'exhausted': False,
            'partial': is_partial,
            'retryable': False,
        })

    previously_partial = set(cursor_state['partial_sources'])

    pending_tasks: list[tuple[str, Callable[[], tuple[dict[str, Any], list[dict[str, Any]]]]]] = []
    if run_ieee:
        if cursor_state['ieee_done'] and totals_mode != 'only':
            was_partial = 'ieee' in previously_partial
            done_total = None if totals_mode == 'defer' else cursor_state['ieee_consumed']
            ieee_window = {
                'entries': [],
                'total': done_total,
                'total_exact': (done_total is not None) and (not was_partial),
                'partial': was_partial,
                'has_more': False,
            }
            _mark_ok('ieee', ieee_window)
        else:
            attempted += 1
            ieee_params: dict[str, Any] = {
                'q': english_query,
                'field': field,
                'sort': downstream_sort,
                'view': normalized_view,
                'k': str(top_k),
                'terms': terms or 'expand',
                'year_from': year_from,
                'year_to': year_to,
            }
            for key in IEEE_FILTER_KEYS:
                if params.get(key):
                    ieee_params[key] = str(params[key])

            def _run_ieee_task(p=ieee_params):
                return _fetch_ieee_window(
                    ieee_search,
                    p,
                    cursor_state['ieee_cursor'],
                    cursor_state['ieee_skip'],
                    limit,
                    totals_mode,
                ), []

            pending_tasks.append(('ieee', _run_ieee_task))

    if run_arxiv:
        if cursor_state['arxiv_done'] and totals_mode != 'only':
            was_partial = 'arxiv' in previously_partial
            done_total = None if totals_mode == 'defer' else cursor_state['arxiv_consumed']
            arxiv_window = {
                'entries': [],
                'total': done_total,
                'total_exact': (done_total is not None) and (not was_partial),
                'partial': was_partial,
                'has_more': False,
            }
            _mark_ok('arxiv', arxiv_window)
        else:
            attempted += 1
            arxiv_low = str(max(low, 1991)) if low is not None else ''
            arxiv_high = str(high) if high is not None else ''
            if high is not None and high < 1991:
                arxiv_window = {'entries': [], 'total': 0 if totals_mode != 'defer' else None, 'total_exact': True, 'partial': False, 'has_more': False}
                _mark_ok('arxiv', arxiv_window)
            else:
                def _run_arxiv_task(a_low=arxiv_low, a_high=arxiv_high):
                    local_notes: list[dict[str, Any]] = []
                    win = _fetch_arxiv_window(
                        arxiv_catalog,
                        query=english_query,
                        field=field,
                        sort=downstream_sort,
                        view=normalized_view,
                        top_k=top_k,
                        terms=terms,
                        category=category,
                        year_from=a_low,
                        year_to=a_high,
                        totals_mode=totals_mode,
                        include_dates=include_dates,
                        source_notes=local_notes,
                        offset=cursor_state['arxiv_offset'],
                        need=limit,
                    )
                    return win, local_notes

                pending_tasks.append(('arxiv', _run_arxiv_task))

    cnki_window = None
    if run_cnki:
        if cursor_state['cnki_done'] and totals_mode != 'only':
            was_partial = 'cnki' in previously_partial
            done_total = None if totals_mode == 'defer' else cursor_state['cnki_consumed']
            cnki_window = {
                'entries': [],
                'total': done_total,
                'total_exact': (done_total is not None) and (not was_partial),
                'partial': was_partial,
                'has_more': False,
            }
            _mark_ok('cnki', cnki_window)
        else:
            attempted += 1

            def _run_cnki_task():
                return _fetch_cnki_window(
                    cnki_catalog, params, query, field, sort, normalized_view, top_k,
                    terms, low, high, totals_mode, cursor_state['cnki_cursor'], cursor_state['cnki_skip'], limit
                ), []

            pending_tasks.append(('cnki', _run_cnki_task))

    def _exec_task(name: str, fn: Callable[[], tuple[dict[str, Any], list[dict[str, Any]]]]):
        try:
            win, notes = fn()
            return ('ok', win, notes)
        except ValueError:
            raise
        except (sqlite3.Error, OSError, RuntimeError, pymysql.MySQLError):
            return ('err', None, [])

    task_outcomes: dict[str, tuple[str, Any, list[dict[str, Any]]]] = {}
    if len(pending_tasks) > 1:
        with ThreadPoolExecutor(max_workers=len(pending_tasks)) as pool:
            futures = [(name, pool.submit(_exec_task, name, fn)) for name, fn in pending_tasks]
            for name, fut in futures:
                task_outcomes[name] = fut.result()
    elif len(pending_tasks) == 1:
        name, fn = pending_tasks[0]
        task_outcomes[name] = _exec_task(name, fn)

    for name, _ in pending_tasks:
        status, win, notes = task_outcomes[name]
        if notes:
            source_notes.extend(notes)
        if status == 'ok':
            if name == 'ieee':
                ieee_window = win
            elif name == 'arxiv':
                arxiv_window = win
            elif name == 'cnki':
                cnki_window = win
            _mark_ok(name, win)
        else:
            _mark_temporary_error(name)

    windows = {'ieee': ieee_window, 'arxiv': arxiv_window, 'cnki': cnki_window}
    entries = {name: (window or {}).get('entries', []) for name, window in windows.items()}
    positions = dict.fromkeys(windows, 0)
    consumed = {name: cursor_state[name + '_consumed'] for name in windows}
    exhausted = {name: cursor_state[name + '_done'] for name in windows}
    boundaries = {'ieee': (cursor_state['ieee_cursor'], cursor_state['ieee_skip']),
                  'cnki': (cursor_state['cnki_cursor'], cursor_state['cnki_skip'])}
    arxiv_offset = cursor_state['arxiv_offset']
    merged_items: list[dict[str, Any]] = []
    use_rrf = sort == 'relevance' and bool(query)
    if totals_mode != 'only':
        while len(merged_items) < limit:
            candidates = [name for name in windows if positions[name] < len(entries[name])]
            if not candidates:
                break
            def rank(name):
                item = entries[name][positions[name]][0]
                priority = -item.get('_tier', 0) if name == 'ieee' else 0
                if use_rrf:
                    return (priority, 1.0 / (RRF_K + consumed[name] + positions[name] + 1), _item_year(item),
                            {'ieee': 1, 'arxiv': 0, 'cnki': -1}[name])
                chronological = _chronological_key(name, item)
                if metric_field:
                    value = item.get(metric_field) if name == 'cnki' else None
                    return (priority, value is not None, value or 0, *chronological)
                return (priority, *chronological)
            name = max(candidates, key=rank)
            entry = entries[name][positions[name]]
            item = {**entry[0], 'source': name}
            if use_rrf:
                item['rrf_rank'] = consumed[name] + positions[name] + 1
            merged_items.append(item)
            positions[name] += 1
            if name == 'arxiv':
                arxiv_offset = entry[1]
            else:
                boundaries[name] = entry[1:3]
                exhausted[name] = entry[3]

    previously_errored = set(cursor_state['errored_sources'])
    for name in VALID_SOURCES:
        window = windows[name]
        if window is None:
            continue
        if totals_mode != 'only':
            exhausted[name] = cursor_state[name + '_done'] or (
                positions[name] == len(entries[name]) and not window['has_more']
            )
        info = sources_info[name]
        info['exhausted'] = exhausted[name]
        info['state'] = 'exhausted' if exhausted[name] else 'ok'
        if info.get('partial'):
            source_notes.append({'source': name, 'code': 'source_partial'})
        if name in previously_errored:
            info['recovered'] = True
            source_notes.append({'source': name, 'code': 'source_recovered_mid_pagination'})

    has_more = normalized_view != 'top' and totals_mode != 'only' and any(
        name in selected and name not in errors and windows[name] is not None and not exhausted[name]
        for name in windows
    )
    cursor_payload: dict[str, Any] = {
        'q': fingerprint, 'ic': boundaries['ieee'][0], 'is': boundaries['ieee'][1],
        'in': consumed['ieee'] + positions['ieee'], 'id': exhausted['ieee'],
        'ao': arxiv_offset, 'an': consumed['arxiv'] + positions['arxiv'], 'ad': exhausted['arxiv'],
        'cc': boundaries['cnki'][0], 'cs': boundaries['cnki'][1],
        'cn': consumed['cnki'] + positions['cnki'], 'cd': exhausted['cnki'],
    }
    if errors:
        cursor_payload['er'] = [name for name in VALID_SOURCES if name in errors]
    partial_sources = [name for name in VALID_SOURCES if sources_info.get(name, {}).get('partial')]
    if partial_sources:
        cursor_payload['pt'] = partial_sources
    next_cursor = _encode_cursor(cursor_payload) if has_more else None

    active_ok_totals = [
        info['total']
        for name, info in sources_info.items()
        if info['status'] == 'ok'
    ]
    has_downstream_partial = any(info.get('partial') for info in sources_info.values())
    partial = bool(errors) or has_downstream_partial
    if errors or totals_mode == 'defer' or any(t is None for t in active_ok_totals):
        combined_total = None
        total_exact = False
    else:
        combined_total = sum(int(t) for t in active_ok_totals)
        total_exact = (not has_downstream_partial) and all(
            info['total_exact'] for info in sources_info.values() if info['status'] == 'ok'
        )

    explanation = (ieee_window or {}).get('query') or (arxiv_window or {}).get('query') or (cnki_window or {}).get('query')
    identifier_fallback = None
    no_matches = (not partial and combined_total == 0) if totals_mode == 'only' else not merged_items
    if not raw_cursor and no_matches:
        # An unfiltered identifier probe must not mask a failed arXiv query.
        fallback_items, matches, fallback_query, identifier_fallback = _identifier_fallback(
            params, query, field, terms, selected, include_dates, ieee_search,
            None if 'arxiv' in errors else arxiv_catalog, cnki_catalog, source_notes)
        if identifier_fallback:
            merged_items = [] if totals_mode == 'only' else fallback_items
            combined_total, total_exact, next_cursor = len(fallback_items), True, None
            explanation = fallback_query or explanation
            for source, total in matches.items():
                sources_info[source].update(
                    status='ok', state='exhausted', total=total, total_exact=True,
                    exhausted=True, partial=False, retryable=False,
                )
                sources_info[source].pop('error', None)
                errors.pop(source, None)
            source_notes = [
                note for note in source_notes
                if not (note.get('code') == 'source_partial' and note.get('source') in matches)
            ]
            partial = bool(errors) or any(info.get('partial') for info in sources_info.values())
    if not identifier_fallback and attempted > 0 and len(errors) == attempted:
        raise UnifiedSearchUnavailable('all_sources_unavailable')

    fulltext = (ieee_window or {}).get('fulltext')
    cnki_ft = (cnki_window or {}).get('fulltext')
    if field == 'body' and cnki_ft is not None:
        if fulltext is None:
            fulltext = cnki_ft
        else:
            enabled = bool(fulltext.get('enabled') or cnki_ft.get('enabled'))
            fulltext = {**cnki_ft, **fulltext, 'enabled': enabled, 'phase': 'ready' if enabled else 'missing',
                        'documents': int(fulltext.get('documents') or 0) + int(cnki_ft.get('documents') or 0)}

    for item in merged_items:
        item.pop('_tier', None)

    return {
        'items': merged_items,
        'total': combined_total,
        'total_exact': total_exact,
        'partial': partial,
        'next_cursor': next_cursor,
        'sort': sort,
        'field': field,
        'view': normalized_view,
        'selected_sources': selected,
        'sources': sources_info,
        'source_notes': source_notes,
        **({'query': explanation} if explanation else {}),
        **({'fulltext': fulltext} if fulltext is not None else {}),
        **({'identifier_fallback': identifier_fallback} if identifier_fallback else {}),
    }

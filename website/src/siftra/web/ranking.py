"""Paper-level Top-K ranking for metadata fields, with explicit match reasons."""
import time
from contextlib import closing
from datetime import datetime
from .index import demotion_filter, filter_clauses, ieee_doi_number_match, interpret, metadata, public_query, validate_year_range
from .query import excerpt, fts_expression, locate, phrase_expression, spans, tokens
from .settings import connect
from .venues import parse_venue_any

FIELDS = ('title', 'keywords', 'authors', 'abstract')
WEIGHTS = {'title': 40.0, 'keywords': 20.0, 'authors': 15.0, 'abstract': 10.0}
CANDIDATES = 300
COLUMNS = ('d.id,d.number,d.doi,d.title,d.authors,d.keywords,d.abstract,d.publication,d.year,d.kind,d.venue,'
           'd.abstract_state,d.keywords_state,d.updated,d.order_number')


def explain(row, groups, query_words):
    """Which query groups matched which stored fields, using the same tokenization as FTS5."""
    reasons, matched = [], {}
    typed_groups = [(group, ' '.join(tokens(group['text']))) for group in groups]
    for field in FIELDS:
        text = row[field]
        field_words = spans(text) if text else []
        terms = []
        for group, typed in typed_groups:
            found = locate(text, group['alternatives'], words=field_words) if field_words else []
            if found:
                spellings = sorted({text[start:end] for start, end, _ in found})
                terms.append({'query': group['text'], 'matched': spellings[:3], 'alias': any(key != typed for _, _, key in found)})
                matched.setdefault(field, []).extend(found)
        if terms:
            reasons.append({'field': field, 'terms': terms})
    title = tokens(row['title'])
    flags = {'exact_title': bool(query_words) and title == query_words,
             'title_phrase': len(query_words) >= 3 and any(title[i:i + len(query_words)] == query_words for i in range(len(title) - len(query_words) + 1)),
             'author_name': 2 <= len(query_words) <= 5 and any(tokens(name) == query_words for name in row['authors'].split(';'))}
    return reasons, flags, matched


def score(groups, reasons, flags, position):
    value = 1.0 / (1 + position)
    value += 1000 if flags['exact_title'] else 500 if flags['title_phrase'] else 0
    value += 300 if flags['author_name'] else 0
    for reason in reasons:
        value += WEIGHTS[reason['field']] * len(reason['terms']) / max(1, len(groups))
    return value


def top(params, *, demoted=None, include_tier=False):
    years = validate_year_range(params)
    totals = params.get('totals', 'include')
    if totals not in ('include', 'defer', 'only'):
        raise ValueError('Invalid totals mode')
    k = max(1, min(100, int(params.get('k', 20))))
    field = params.get('field', 'all')
    if field not in ('all', 'title', 'authors', 'keywords', 'abstract'):
        raise ValueError('Invalid search field')
    query = str(params.get('q') or '').strip()
    if len(query) > 200:
        raise ValueError('Search is limited to 200 characters')
    with closing(connect('search.sqlite', read_only=True)) as db:
        db.execute('BEGIN')
        meta = metadata(db)
        started = time.monotonic()
        db.set_progress_handler(lambda: int(time.monotonic() - started > 4), 10000)
        venue_any = parse_venue_any(params.get('venue_any'))
        understood = interpret(params, field)
        exact_key = 'number' if 'number' in understood else 'doi' if 'doi' in understood else None
        clauses, args, author_filtered, filtered = filter_clauses(
            db, params, years, venue_any, exact_identifier=exact_key is not None)
        where = (' AND ' + ' AND '.join(clauses)) if clauses else ''
        groups = understood.get('groups') or []
        query_words = tokens(query) if groups else []
        candidates, order = {}, []
        tiers = {}
        title_words = query_words if field in ('all', 'title') else []
        membership = demotion_filter(db, demoted, bool(groups), title_words, title_column='d.title') if demoted and not exact_key else None

        def collect(sql, values, tier=0):
            for row in db.execute(sql, values):
                if row['id'] not in candidates:
                    candidates[row['id']] = dict(row)
                    order.append(row['id'])
                    tiers[row['id']] = tier

        def collect_tier(source, conditions, values, sort, limit, tier):
            if membership:
                clause, numbers = membership
                conditions = [*conditions, clause if tier else 'NOT (' + clause + ')']
                values = (*values, numbers)
            search_where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
            collect('SELECT ' + COLUMNS + ' FROM ' + source + search_where + ' ORDER BY ' + sort + ' LIMIT ?',
                    (*values, limit), tier)

        if exact_key:
            fallback = None if params.get('cursor') else ieee_doi_number_match(db, understood, clauses, args)
            clause, values = fallback or ('d.' + exact_key + '=?', [understood[exact_key]])
            collect('SELECT ' + COLUMNS + ' FROM docs d WHERE ' + clause + where + ' LIMIT 1', (*values, *args))
            total = None if totals == 'defer' else len(candidates)
        elif groups:
            expression = fts_expression(groups, None if field == 'all' else field)
            join = 'search CROSS JOIN docs d INDEXED BY docs_facets_by_id ON d.id=search.rowid'
            if totals != 'only':
                searches = [(expression, CANDIDATES)]
                # Whole-title and full-name phrases can rank below long abstracts in BM25; recall them directly.
                if len(query_words) >= 3 and field in ('all', 'title'):
                    searches.append((phrase_expression(query_words, 'title'), 50))
                if 2 <= len(query_words) <= 5 and field in ('all', 'authors'):
                    searches.append((phrase_expression(query_words, 'authors'), 100))
                def collect_fts(tier):
                    for match, limit in searches:
                        collect_tier(join, ['search MATCH ?', *clauses], (match, *args), 'search.rank', limit, tier)
                collect_fts(0)
                if membership and len(order) < k:
                    collect_fts(1)
            if totals == 'defer':
                total = None
            else:
                count = ('SELECT COUNT(*) FROM search' if not filtered else 'SELECT COUNT(*) FROM ' + join) + ' WHERE search MATCH ?' + where
                total = db.execute(count, (expression, *args)).fetchone()[0]
        else:
            # Browsing or author-identity results have no text score; keep their stable year order.
            if totals != 'only':
                source = 'docs d INDEXED BY docs_year' if not clauses else 'docs d'
                sort = 'd.year DESC,d.order_number DESC,d.number DESC'
                collect_tier(source, clauses, args, sort, k, 0)
                if membership and len(order) < k:
                    collect_tier(source, clauses, args, sort, k - len(order), 1)
            total = None if totals == 'defer' else db.execute('SELECT COUNT(*) FROM docs d' + (' WHERE ' + ' AND '.join(clauses) if clauses else ''), args).fetchone()[0]
        ranked = []
        if totals != 'only':
            for position, doc_id in enumerate(order):
                row = candidates[doc_id]
                reasons, flags, matched = explain(row, groups, query_words) if groups else ([], {'exact_title': False, 'title_phrase': False, 'author_name': False}, {})
                if exact_key:
                    flags['exact_identifier'] = 'number' if understood.get('fallback_number') else exact_key
                value = score(groups, reasons, flags, position) if groups else -position
                snippet_field = next((name for name in ('abstract', 'keywords') if matched.get(name)), None)
                item = {key: row[key] for key in ('number', 'doi', 'title', 'authors', 'publication', 'year', 'kind', 'venue',
                                                   'abstract_state', 'keywords_state', 'updated', 'order_number')}
                item.update(snippet=row['abstract'][:400], rank=value, reasons=reasons, flags=flags,
                            _tier=tiers[doc_id],
                            excerpt=({'field': snippet_field, **excerpt(row[snippet_field], matched[snippet_field])} if snippet_field else None))
                ranked.append(item)
            ranked.sort(key=lambda item: (item['_tier'], -item['rank']))
            for index, item in enumerate(ranked[:k], 1):
                item['position'] = index
                if not include_tier:
                    item.pop('_tier')
        try:
            stale = time.time() - datetime.fromisoformat(meta['checked_at']).timestamp() > 120
        except (KeyError, TypeError, ValueError):
            stale = True
        return {'items': [] if totals == 'only' else ranked[:k], 'total': total, 'view': 'top', 'k': k, 'candidates': len(order),
                'index': meta, 'query': public_query(understood), 'next_cursor': None,
                'partial': meta.get('phase') != 'ready' or bool(meta.get('error')) or stale or
                           (author_filtered and meta.get('authors_phase') != 'ready')}

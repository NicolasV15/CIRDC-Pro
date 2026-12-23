import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from .auth import Accounts
from .account_api import admin_account_routes, auth_routes, registration_open
from .access import authentication_required, SearchRateLimiter
from .index import metadata, publication_year_range, search, validate_year_range
from .query import article_number
from .settings import connect
from .resources import ResourceProviders
from .http_cache import CatalogCache, PublicTextCompression
from .authors import author_references, find_authors, get_author, attach_author_references
from .venues import parse_venue_any, attach_series
from .. import __version__
from ..api import invoke
from ..compat import cookie_get, env_get
from ..store import Store


def response(value, status=200):
    return JSONResponse({'schema_version': 1, 'version': __version__, **value}, status_code=status,
                        headers={'Cache-Control': 'no-store'})


class SiteDirectory:
    """Paper identities and cached-PDF routes of this deployment, for favorites and their archives."""

    def __init__(self, config, resources, arxiv_catalog, cnki_catalog=None):
        self.config, self.resources, self.catalog = config, resources, arxiv_catalog
        self.cnki_catalog = cnki_catalog

    def ieee(self, numbers, *, include_publication=False):
        numbers = [n for n in dict.fromkeys(numbers) if re.fullmatch(r'[0-9]{1,64}', n)]
        if not numbers:
            return {}
        with closing(Store(self.config)) as store:
            rows = store.execute('SELECT number,data FROM papers WHERE number IN (' + ','.join(['%s'] * len(numbers)) + ')',
                                 tuple(numbers))
        result = {}
        for row in rows:
            record = json.loads(row['data']) if isinstance(row['data'], str) else row['data']
            year = str(record.get('publicationYear', ''))
            result[str(row['number'])] = {'title': str(record.get('articleTitle') or ''),
                                          'year': int(year) if year.isdigit() else None}
            if include_publication:
                result[str(row['number'])]['publication'] = str(record.get('publicationTitle') or '')
        return result

    def arxiv(self, paper_id):
        return self.catalog.paper(paper_id=paper_id) if self.catalog else None

    def arxiv_many(self, paper_ids):
        ids = [pid for pid in dict.fromkeys(str(n) for n in paper_ids) if re.fullmatch(r'[0-9]{1,64}', pid)]
        if not ids or not self.catalog:
            return {}
        if callable(getattr(self.catalog, 'papers_by_ids', None)):
            return self.catalog.papers_by_ids(ids)
        result = {}
        for pid in ids:
            paper = self.catalog.paper(paper_id=pid)
            if paper:
                result[pid] = paper
        return result

    def cnki(self, paper_id):
        return self.cnki_catalog.paper(paper_id=paper_id) if self.cnki_catalog else None

    def cnki_many(self, paper_ids):
        ids = [pid for pid in dict.fromkeys(str(n) for n in paper_ids) if re.fullmatch(r'[0-9]{1,64}', pid)]
        if not ids or not self.cnki_catalog:
            return {}
        if callable(getattr(self.cnki_catalog, 'papers_by_ids', None)):
            return self.cnki_catalog.papers_by_ids(ids)
        result = {}
        for pid in ids:
            paper = self.cnki_catalog.paper(paper_id=pid)
            if paper:
                result[pid] = paper
        return result

    def pdf_route(self, source, paper_id, version):
        return self.pdf_routes([{'source': source, 'paper_id': paper_id, 'version': version}]).get((source, paper_id, version))

    def pdf_routes(self, rows):
        routes = {}
        ieee_items = []
        for row in rows:
            source, paper_id, version = row['source'], row['paper_id'], row['version']
            key = (source, paper_id, version)
            if key in routes:
                continue
            if source == 'cnki':
                routes[key] = f'/api/resources/cnki/papers/{paper_id}/pdf' if self.cnki_catalog else None
            elif source == 'arxiv':
                routes[key] = f'/api/arxiv/papers/{paper_id}/versions/{version}/files/pdf' if self.catalog else None
            else:
                routes[key] = None
                ieee_items.append((key, {'number': paper_id}))
        if ieee_items:
            self.resources.attach([item for _, item in ieee_items])
            for key, item in ieee_items:
                for resource in item.get('resources', []):
                    href = str(resource.get('href', ''))
                    if (resource.get('kind') == 'pdf' or resource.get('media_type') == 'application/pdf') and re.fullmatch(r'/api/[A-Za-z0-9_./%-]+', href) and '..' not in href:
                        routes[key] = href
                        break
        return routes


def create_app(config, interface='reader', resource_providers=None, reader_auth=None):
    if interface not in ('reader', 'admin'):
        raise ValueError('Invalid interface')
    requires_auth = authentication_required(interface, reader_auth)
    public_reader = interface == 'reader' and not requires_auth
    accounts = Accounts()
    resources = resource_providers if resource_providers is not None else ResourceProviders(config, interface)
    search_demotions = getattr(resources, 'search_demotions', lambda: ('', frozenset()))
    registration = registration_open(interface, public_reader)
    cookie = 'siftra_' + interface
    legacy_cookie = 'cirdc_' + interface
    static_override = env_get('SIFTRA_WEB_STATIC', 'CIRDC_WEB_STATIC')
    static = Path(static_override).expanduser() if static_override else Path(__file__).parent / 'static'
    search_limit = SearchRateLimiter()

    class Guard(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            path = request.url.path
            agent_request = (interface == 'reader' and path.startswith('/api/agent/v1/')
                             and '..' not in path.split('/'))
            if interface == 'reader' and (path.startswith('/admin') or path.startswith('/api/admin')):
                return response({'error': 'not_found'}, 404)
            if interface == 'admin' and request.url.hostname not in ('localhost', '127.0.0.1', '::1'):
                return response({'error': 'invalid_host'}, 400)
            try:
                method = getattr(resources, 'request_policy', None)
                policy = await run_in_threadpool(method, request) if method else None
            except Exception as error:
                status = getattr(error, 'status', 503)
                return response({'error': getattr(error, 'code', 'resource_unavailable')}, status)
            policy = policy or {}
            if agent_request:
                mcp_post = request.method == 'POST' and path == '/api/agent/v1/mcp'
                ieee_ensure_post = request.method == 'POST' and bool(re.fullmatch(r'/api/agent/v1/papers/[0-9]{1,64}/ensure', path))
                cnki_ensure_post = request.method == 'POST' and bool(re.fullmatch(r'/api/agent/v1/cnki/papers/[0-9]{1,64}/ensure', path))
                has_arxiv_resources = any(getattr(p, 'identifier', None) == 'arxiv-resources'
                                          for p in getattr(resources, 'providers', []))
                arxiv_ensure_post = (
                    request.method == 'POST' and has_arxiv_resources
                    and bool(re.fullmatch(r'/api/agent/v1/arxiv/papers/[0-9]{1,64}/versions/[0-9]{1,64}/ensure', path))
                )
                body_limit = (65536 if mcp_post else 4096 if ieee_ensure_post else
                              1024 if (cnki_ensure_post or arxiv_ensure_post) else 0)
                policy = {'machine': True,
                          'write': mcp_post or ieee_ensure_post or cnki_ensure_post or arxiv_ensure_post,
                          'body_limit': body_limit}
            from .references import enabled as references_enabled
            from .paper_citations import enabled as citations_enabled
            from .patent_citations import enabled as patent_citations_enabled
            if (interface == 'reader' and request.method == 'POST' and references_enabled(config)
                    and re.fullmatch(r'/api/papers/[0-9]{1,64}/references/ensure', path)):
                policy = {**policy, 'write': True, 'body_limit': 1024}
            if (interface == 'reader' and request.method == 'POST' and citations_enabled(config)
                    and re.fullmatch(r'/api/papers/[0-9]{1,64}/citations/ensure', path)):
                policy = {**policy, 'write': True, 'body_limit': 1024}
            if (interface == 'reader' and request.method == 'POST' and patent_citations_enabled(config)
                    and re.fullmatch(r'/api/papers/[0-9]{1,64}/patent-citations/ensure', path)):
                policy = {**policy, 'write': True, 'body_limit': 1024}
            from .maintenance import enabled as maintenance_enabled
            if (interface == 'reader' and request.method == 'POST' and maintenance_enabled(config)
                    and re.fullmatch(r'/api/papers/[0-9]{1,64}/metadata/ensure', path)):
                policy = {**policy, 'write': True, 'body_limit': 1024}
            if (interface == 'reader' and request.method == 'POST'
                    and re.fullmatch(r'/api/cnki/papers/[0-9]{1,64}(?:/resources)?/ensure', path)):
                policy = {**policy, 'write': True, 'body_limit': 1024}
            if interface == 'reader' and request.method == 'POST' and path == '/api/resources/cnki/archives':
                policy = {**policy, 'write': True, 'body_limit': 65536}
            machine = policy.get('machine', False)
            if interface == 'reader' and re.fullmatch(r'/api/author-profiles/ieee/[0-9]{1,64}/ensure', path):
                policy = {**policy, 'write': True}
            personal_request = path.startswith(('/api/me/', '/api/auth/'))
            if (public_reader or agent_request) and path.startswith('/api/'):
                if request.method not in ('GET', 'HEAD') and not policy.get('write') and not personal_request:
                    result = response({'error': 'read_only'}, 405)
                    result.headers['Allow'] = 'GET, HEAD'
                    return result
            if interface == 'admin' and request.method == 'POST' and path == '/api/admin/cnki/inbox/upload':
                policy = {**policy, 'body_limit': 16 * 1024 * 1024}
            if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
                origin = request.headers.get('origin')
                expected = str(request.base_url).rstrip('/')
                if not machine and (not origin or origin.rstrip('/') != expected):
                    return response({'error': 'origin_rejected'}, 403)
                length = request.headers.get('content-length', '0')
                if not length.isdigit() or int(length) > policy.get('body_limit', 32768):
                    return response({'error': 'request_too_large'}, 413)
            # Anonymous public visitors are never looked up; a signed-in reader keeps their session.
            token = cookie_get(request.cookies, cookie, legacy_cookie)
            user = None if agent_request or public_reader and not token else await run_in_threadpool(accounts.session, token, interface)
            request.state.user = user
            request.state.public_reader = public_reader
            if path.startswith('/api/') and path not in ('/api/auth/session', '/api/auth/login', '/api/auth/register'):
                if not user and (not public_reader and not machine or path.startswith('/api/me/')):
                    return response({'error': 'authentication_required'}, 401)
                # Public browsing continues for a reader who must change a password; personal features wait.
                if user and user['must_change'] and path not in ('/api/auth/password', '/api/auth/logout') and (
                        not public_reader or path.startswith('/api/me/')):
                    return response({'error': 'password_change_required'}, 403)
                if interface == 'admin' and user['role'] != 'admin':
                    return response({'error': 'administrator_required'}, 403)
                if user and not machine and request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and not secrets.compare_digest(request.headers.get('x-csrf-token', ''), user['csrf']):
                    return response({'error': 'csrf_rejected'}, 403)
                if path in ('/api/papers', '/api/agent/v1/papers', '/api/search/unified', '/api/agent/v1/search',
                            '/api/arxiv/papers', '/api/agent/v1/arxiv/papers', '/api/cnki/papers', '/api/agent/v1/cnki/papers'):
                    key = ('ip', request.client.host if request.client else 'unknown') if public_reader or agent_request else ('account', user['username'])
                    if not search_limit.allow(key):
                        retry_after = search_limit.retry_after(key)
                        if agent_request:
                            from .agent import answer as agent_answer, error_value as agent_error_value
                            return agent_answer(agent_error_value('rate_limited', 429, retry_after_seconds=retry_after), 429)
                        limited = response({'error': 'rate_limited'}, 429)
                        limited.headers['Retry-After'] = str(retry_after)
                        return limited
            try:
                result = await call_next(request)
            except Exception:
                return response({'error': 'service_unavailable', 'message': '服务暂时不可用，请稍后重试。'}, 503)
            if path in ('/assets/theme-init.js', '/assets/themes.css'):
                result.headers['Cache-Control'] = 'no-cache'
            result.headers['X-Content-Type-Options'] = 'nosniff'
            result.headers['Referrer-Policy'] = 'same-origin'
            result.headers.setdefault('X-Frame-Options', 'DENY')
            result.headers.setdefault('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'")
            return result

    async def body(request):
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 32768:
                raise ValueError('Request too large')
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('Expected an object')
        return data

    def papers(request):
        totals = request.query_params.get('totals', 'include')
        if totals not in ('include', 'defer', 'only'):
            return response({'error': 'invalid_query'}, 422)
        try:
            years = validate_year_range(request.query_params)
        except (ValueError, TypeError):
            return response({'error': 'invalid_query', 'message': '年份范围无效，请确保起始年份不晚于结束年份。'}, 422)
        try:
            venue_any = parse_venue_any(request.query_params.get('venue_any'))
        except ValueError:
            return response({'error': 'invalid_query', 'message': '刊会编号参数无效，最多支持 32 个编号。'}, 422)
        query = request.query_params.get('q', '').strip()
        field = request.query_params.get('field', 'all')
        if len(query) > (600 if field == 'body' else 200):
            return response({'error': 'invalid_query', 'message': '正文检索最多 600 个字符。' if field == 'body' else '搜索词最多 200 个字符。'}, 422)
        if field == 'body':
            return body_search(dict(request.query_params))
        number = article_number(query, allow_bare=field != 'authors')
        if (number and not (request.query_params.get('author_id') or request.query_params.get('author_unidentified'))
                and request.query_params.get('author_source', '') in ('', 'ieee')):
            with closing(Store(config)) as store:
                rows = store.execute('SELECT * FROM papers WHERE number=%s', (number,))
            if rows:
                from .index import project
                p = project(rows[0])
                keys = ['number', 'doi', 'title', 'authors', 'keywords', 'abstract', 'year', 'kind', 'venue',
                        'publication', 'abstract_state', 'keywords_state', 'updated', 'order_number']
                item = dict(zip(keys, p))
                item['snippet'] = item.pop('abstract')[:400]
                attach_series([item])
                if venue_any and not set(venue_any).intersection([item['venue'], *item['venue_series']]):
                    return response({'items': [], 'total': 0, 'next_cursor': None, 'direct': True, 'partial': False})
                for name in ['kind', 'venue', 'abstract_state', 'keywords_state']:
                    value = request.query_params.get(name)
                    if name == 'kind' and value == 'Journals' and item[name] in ('Early Access Articles', 'Magazines'):
                        continue
                    if name == 'venue' and value and value != str(item[name]):
                        if value in item.get('venue_series', ()):
                            continue
                    if value and value != str(item[name]):
                        return response({'items': [], 'total': 0, 'next_cursor': None, 'direct': True, 'partial': False})
                for name, before in [('year_from', True), ('year_to', False)]:
                    if name in years:
                        if (before and item['year'] < years[name]) or (not before and item['year'] > years[name]):
                            return response({'items': [], 'total': 0, 'next_cursor': None, 'direct': True, 'partial': False})
                raw = rows[0]['data']
                if totals == 'only':
                    return response({'items': [], 'total': 1, 'next_cursor': None, 'direct': True, 'partial': False})
                item['author_refs'] = author_references(json.loads(raw) if isinstance(raw, str) else raw)
                resources.attach([item])
                return response({'items': [item], 'total': 1, 'next_cursor': None, 'direct': True, 'partial': False})
        started = time.monotonic()
        try:
            if request.query_params.get('view', 'all') not in ('all', 'top'):
                raise ValueError('Invalid result view')
            token, demoted = search_demotions()
            if request.query_params.get('view') == 'top':
                from .ranking import top
                value = top(dict(request.query_params), demoted=demoted)
            else:
                value = search(dict(request.query_params), demoted=demoted, demotion_token=token)
            if value['items']:
                attach_series(value['items'])
                attach_author_references(value['items'])
                resources.attach(value['items'])
            return response(value)
        except (ValueError, TypeError):
            return response({'error': 'invalid_query', 'message': '查询参数无效，请检查搜索词、年份或翻页链接。'}, 422)
        except sqlite3.OperationalError as exc:
            qp = request.query_params
            logging.getLogger('siftra.web').warning(
                'search_busy path=%s seconds=%.3f view=%s field=%s sort=%s totals=%s has_cursor=%s has_venue_any=%s q_len=%d error=%s',
                request.url.path, time.monotonic() - started, qp.get('view', 'all'), qp.get('field', 'all'),
                qp.get('sort', ''), qp.get('totals', 'include'), bool(qp.get('cursor')),
                bool(qp.get('venue_any')), len(query), type(exc).__name__,
            )
            return response({'error': 'search_busy', 'message': '检索超时或索引繁忙，请缩小范围后重试。'}, 503)

    def body_search(params):
        from .fulltext import search_body
        started = time.monotonic()
        try:
            value = search_body(params)
            if value['items']:
                attach_series(value['items'])
                attach_author_references(value['items'])
                resources.attach(value['items'])
            return response(value)
        except (ValueError, TypeError):
            return response({'error': 'invalid_query', 'message': '查询参数无效，请检查搜索词、年份或翻页链接。'}, 422)
        except sqlite3.OperationalError as exc:
            logging.getLogger('siftra.web').warning(
                'search_busy path=/api/papers field=body seconds=%.3f view=%s sort=%s totals=%s has_cursor=%s has_venue_any=%s q_len=%d error=%s',
                time.monotonic() - started, params.get('view', 'all'), params.get('sort', 'relevance'),
                params.get('totals', 'include'), bool(params.get('cursor')),
                bool(params.get('venue_any')), len(str(params.get('q') or '').strip()), type(exc).__name__,
            )
            return response({'error': 'search_busy', 'message': '检索超时或索引繁忙，请缩小范围后重试。'}, 503)

    def passages(request):
        number = request.path_params['number']
        if not re.fullmatch(r'[0-9]{1,64}', number):
            return response({'error': 'invalid_number'}, 422)
        from .fulltext import paper_passages
        try:
            return response(paper_passages(number, dict(request.query_params)))
        except (ValueError, TypeError):
            return response({'error': 'invalid_query', 'message': '查询参数无效，请检查搜索词、年份或翻页链接。'}, 422)
        except sqlite3.OperationalError:
            return response({'error': 'search_busy', 'message': '检索超时或索引繁忙，请缩小范围后重试。'}, 503)

    def fulltext_status(request):
        from .fulltext import status
        return response({'fulltext': status()})

    def paper(request):
        number = request.path_params['number']
        if not re.fullmatch(r'[0-9]{1,64}', number):
            return response({'error': 'invalid_number'}, 422)
        with closing(Store(config)) as store:
            rows = store.execute('SELECT * FROM papers WHERE number=%s', (number,))
        if not rows:
            return response({'error': 'not_found'}, 404)
        item = rows[0]
        item['record'] = json.loads(item.pop('data'))
        item.pop('pdf_path', None)  # Filesystem locations stay on the server.
        item['updated_at'] = str(item['updated_at'])
        item['author_refs'] = author_references(item['record'])
        attach_series([item])
        resources.attach([item])
        return response({'paper': item, 'read_at': datetime.now(timezone.utc).isoformat()})

    venues_cache = CatalogCache()

    def venues(request):
        def build():
            with closing(Store(config)) as store:
                rows = store.execute('SELECT kind,number,data FROM venues ORDER BY kind,number')
            values = []
            for row in rows:
                data = json.loads(row['data'])
                values.append({'kind': row['kind'], 'number': row['number'], 'title': str(data.get('title') or data.get('parentTitle') or data.get('publicationTitle') or row['number'])})
            return response({'items': values}).body
        return venues_cache.response(request, build)

    def overview(request):
        with closing(connect('search.sqlite', read_only=True)) as db:
            value = {**metadata(db), 'year_range': publication_year_range(db)}
        summary = value.get('overview')
        method = getattr(resources, 'coverage', None)
        coverage = method() if callable(method) else []
        if isinstance(summary, dict) and coverage:
            value = {**value, 'overview': {**summary, 'resource_coverage': coverage}}
        return response({'index': value, 'overview': value.get('overview'), 'interface': interface})

    def authors(request):
        try:
            return response(find_authors(dict(request.query_params)))
        except (ValueError, TypeError):
            return response({'error': 'invalid_author_query', 'message': '请输入作者姓名或 IEEE 作者 ID。'}, 422)
        except sqlite3.OperationalError:
            return response({'error': 'author_index_busy', 'message': '作者索引准备中或查询繁忙，请稍后重试。'}, 503)

    def author(request):
        try:
            value = get_author(request.path_params['source'], request.path_params['author_id'])
        except ValueError:
            return response({'error': 'invalid_author_reference'}, 422)
        return response({'author': value}, 200 if value else 404)

    def author_profile(request):
        from ..author_profiles import AuthorError, AuthorRepository, identity
        source, aid = request.path_params['source'], request.path_params['author_id']
        try:
            identity(aid, source)
        except AuthorError:
            return response({'error': 'invalid_author_reference'}, 422)
        from .author_acquisition import call
        try:
            acquisition = call(config, 'read', aid)
        except Exception:
            acquisition = {'state': 'unavailable'}
        # The worker writes the profile before completing its queue entry.
        # Read the profile after reading the queue to avoid reporting complete
        # with an earlier, empty database snapshot.
        with closing(Store(config)) as store:
            value = AuthorRepository(store, config.state_dir).show(aid, public=True)
        return response({'status': 'ready' if value else 'not_fetched', 'author': value, 'acquisition': acquisition})

    def shell(request):
        if not (static / 'index.html').exists():
            return response({'error': 'frontend_not_built'}, 503)
        if interface == 'reader' and env_get('SIFTRA_CNKI_READER_CONFIG', 'CIRDC_CNKI_READER_CONFIG'):
            page = (static / 'index.html').read_text().replace(
                '</head>', '<meta name="siftra-cnki" content="enabled"><meta name="cirdc-cnki" content="enabled"></head>'
            )
            return HTMLResponse(page, headers={'Cache-Control': 'no-store'})
        return FileResponse(static / 'index.html', headers={'Cache-Control': 'no-store'})

    def health(request):
        return response({'status': 'ok', 'interface': interface})

    research_mcp = None
    routes = [Route('/healthz', health), *auth_routes(accounts, interface, public_reader, registration, response, body)]
    from .maintenance import routes as maintenance_routes
    routes += maintenance_routes(config,response,interface)
    if interface == 'reader':
        from .author_acquisition import routes as author_routes
        routes += author_routes(config,response)
    if interface == 'reader':
        from .references import routes as reference_routes
        routes += reference_routes(config, response)
        from .paper_citations import routes as citation_routes
        routes += citation_routes(config, response)
        from .patent_citations import routes as patent_citation_routes
        routes += patent_citation_routes(config, response)
        routes += [Route('/api/papers', papers), Route('/api/papers/{number}', paper),
                   Route('/api/papers/{number}/passages', passages), Route('/api/fulltext/status', fulltext_status),
                   Route('/api/venues', venues), Route('/api/overview', overview),
                   Route('/api/author-profiles/{source}/{author_id}', author_profile),
                   Route('/api/authors', authors), Route('/api/authors/{source}/{author_id}', author)]
        from .arxiv import configured_catalog, routes as arxiv_routes
        arxiv_catalog = configured_catalog()
        if arxiv_catalog is not None:
            routes += arxiv_routes(arxiv_catalog)
            routes += arxiv_routes(arxiv_catalog, prefix='/api/agent/v1/arxiv')
        from .cnki import Catalog as CnkiCatalog, routes as cnki_routes
        cnki_profile = env_get('SIFTRA_CNKI_READER_CONFIG', 'CIRDC_CNKI_READER_CONFIG')
        cnki_catalog = CnkiCatalog(cnki_profile) if cnki_profile else None
        if cnki_catalog is not None:
            routes += cnki_routes(cnki_catalog)
            routes += cnki_routes(cnki_catalog, prefix='/api/agent/v1/cnki')
        from .cnki_acquisition import acquisition_routes
        routes += acquisition_routes(cnki_catalog)
        from .cnki_agent import routes as cnki_agent_routes
        routes += cnki_agent_routes(cnki_catalog)
        if cnki_catalog is not None:
            routes += cnki_agent_routes(cnki_catalog, prefix='/api/agent/v1/cnki')

        def ieee_query(params, demoted, token):
            if params.get('field') == 'body':
                from .fulltext import search_body
                value = search_body(params)
            elif params.get('view') == 'top':
                from .ranking import top
                value = top(params, demoted=demoted, include_tier=True)
            else:
                value = search(params, demoted=demoted, demotion_token=token, include_tier=True)
            if value['items']:
                attach_series(value['items'])
                attach_author_references(value['items'])
                resources.attach(value['items'])
            return value

        def unified_papers(request):
            from .unified_search import UnifiedSearchUnavailable, unified_search
            try:
                params = dict(request.query_params)
                token, demoted = search_demotions() if params.get('field', '').strip().lower() != 'body' else ('', None)
                value = unified_search(params, ieee_search=lambda query: ieee_query(query, demoted, token),
                                       arxiv_catalog=arxiv_catalog, cnki_catalog=cnki_catalog, demotion_token=token)
                return response(value)
            except (ValueError, TypeError):
                return response({'error': 'invalid_query', 'message': '查询参数无效，请检查搜索词、来源、年份或翻页链接。'}, 422)
            except UnifiedSearchUnavailable:
                return response({'error': 'search_busy', 'message': '检索超时或索引繁忙，请缩小范围后重试。'}, 503)

        routes.append(Route('/api/search/unified', unified_papers))
        routes += resources.routes()
        from .personal import Archives, Personal, routes as personal_routes
        directory = SiteDirectory(config, resources, arxiv_catalog, cnki_catalog)
        personal = Personal(accounts, directory)
        routes += personal_routes(personal, Archives(personal, lambda: app), response, body)
        from .cross_links import routes as cross_link_routes
        routes += cross_link_routes(arxiv_catalog, directory, response)
        from .agent import AgentAPI, arxiv_resource_routes
        routes += arxiv_resource_routes(resources, arxiv_catalog)
        def _read_index_status():
            try:
                with closing(connect('search.sqlite', read_only=True)) as db:
                    return metadata(db)
            except Exception:
                return {}

        agent_api = AgentAPI(resources, papers, paper, unified=unified_papers,
                             arxiv_catalog=arxiv_catalog, cnki_catalog=cnki_catalog,
                             config=config, index_status=_read_index_status)
        routes += agent_api.routes()
        from .agent_mcp import ResearchMCP, MCP_PATH
        research_mcp = ResearchMCP()
        research_mcp.agent_api = agent_api
        routes.append(Route(MCP_PATH, research_mcp))
    else:
        def runs(request):
            from ..engine import Service
            with closing(Store(config)) as store:
                values = store.execute('SELECT id,status,params,error,heartbeat,created_at FROM runs ORDER BY created_at DESC,id DESC LIMIT 50')
                service = Service(config, store=store, provider=object())
                for value in values:
                    value['params'] = json.loads(value['params'])
                    for name in ['heartbeat', 'created_at']:
                        value[name] = str(value[name])
                    compatibility = service.assess_run_compatibility(run=value, run_id=value['id'])
                    value['compatibility'] = compatibility
                    value['actions'] = service._run_actions(compatibility, value)
            maintenance_managed = bool((config.web.get('maintenance') or {}).get('enabled'))
            return response({'items': values, 'maintenance_managed': maintenance_managed})

        def run_status(request):
            value = invoke('status', config, run_id=request.path_params['run_id'])
            return response(value)

        def logs(request):
            run_id = request.path_params['run_id']
            if not re.fullmatch(r'[0-9a-f]{32}', run_id):
                return response({'error': 'invalid_job'}, 422)
            path = config.state_dir / 'logs' / (run_id + '.log')
            content = ''
            if path.is_file():
                with path.open('rb') as stream:
                    stream.seek(max(0, path.stat().st_size - 65536))
                    content = stream.read(65536).decode('utf-8', errors='replace')
            for key in ['password', 'user']:
                secret = config.mysql.get(key)
                if secret:
                    content = content.replace(str(secret), '[redacted]')
            return response({'log': content})

        async def operation(request):
            from ..engine import Service
            action = request.path_params['action']
            if action not in ('doctor', 'plan', 'update', 'resume', 'retry'):
                return response({'error': 'not_found'}, 404)
            try:
                data = await body(request)
                if not isinstance(data, dict):
                    raise ValueError()
                params = {}
                compat_rejection = None
                if action in ('plan', 'update'):
                    stage = data.get('stage', 'all')
                    raw_scope = {k: v for k, v in data.items() if v is not None and v != ''}
                    raw_scope['stage'] = stage
                    scope_check = Service(config, store=object(), provider=object()).assess_run_compatibility(params=raw_scope)
                    if action == 'update' and not scope_check['executable']:
                        compat_rejection = scope_check
                    else:
                        params['stage'] = stage
                        if params['stage'] not in ('all', 'catalog', 'metadata', 'enrich'):
                            raise ValueError()
                    if data.get('publication'):
                        if not re.fullmatch(r'[0-9]{1,64}', str(data['publication'])):
                            raise ValueError()
                        params['publication'] = str(data['publication'])
                    if data.get('year'):
                        params['year'] = int(data['year'])
                        if not 1800 <= params['year'] <= 2200:
                            raise ValueError()
                    if 'workers' in data and data['workers'] is not None:
                        params['workers'] = data['workers']
                if action in ('resume', 'retry'):
                    if not re.fullmatch(r'[0-9a-f]{32}', str(data.get('run_id', ''))):
                        raise ValueError()
                    params['run_id'] = data['run_id']
                if compat_rejection is not None:
                    value = {'status': 'error', 'error': compat_rejection['code'],
                             'code': compat_rejection['code'], 'owner': compat_rejection['owner'],
                             'message': compat_rejection['reason']}
                elif action in ('update', 'resume', 'retry') and (config.web.get('maintenance') or {}).get('enabled'):
                    value = await run_in_threadpool(invoke, action, config, **params)
                elif action in ('resume', 'retry'):
                    def _check_run():
                        with closing(Store(config)) as store:
                            svc = Service(config, store=store, provider=object())
                            return svc.assess_run_compatibility(run_id=params['run_id'])
                    try:
                        run_check = await run_in_threadpool(_check_run)
                    except ValueError as err:
                        run_check = {'executable': False, 'owner': 'website_compat',
                                     'code': getattr(err, 'code', 'operation_failed'), 'reason': str(err)}
                    except Exception:
                        run_check = None
                    if run_check is not None and not run_check['executable']:
                        value = {'status': 'error', 'error': run_check['code'],
                                 'code': run_check['code'], 'owner': run_check['owner'],
                                 'message': run_check['reason']}
                    else:
                        preflight = await run_in_threadpool(invoke, 'doctor', config)
                        if preflight.get('status') != 'ready':
                            return response({'error': 'preflight_failed', 'message': '数据库或元数据目录尚未就绪，请先检查服务预检。'}, 503)
                        value = await run_in_threadpool(invoke, action, config, **params)
                else:
                    if action == 'update':
                        preflight = await run_in_threadpool(invoke, 'doctor', config)
                        if preflight.get('status') != 'ready':
                            return response({'error': 'preflight_failed', 'message': '数据库或元数据目录尚未就绪，请先检查服务预检。'}, 503)
                    value = await run_in_threadpool(invoke, action, config, **params)
            except (ValueError, TypeError):
                return response({'error': 'invalid_parameters'}, 422)
            if value.get('status') == 'error' and 'error' not in value:
                value = {**value, 'error': value.get('code', 'operation_failed')}
            await run_in_threadpool(accounts.audit, request.state.user['username'], action,
                                    value.get('run_id', params.get('run_id', '')), json.dumps(params))
            return response(value, 409 if value.get('status') == 'error' else 202 if action in ('update', 'resume', 'retry') else 200)

        def resource_settings(request):
            return response({'items': resources.settings()})

        def resource_requests(request):
            from .resource_errors import diagnostics
            return response(diagnostics())

        async def configure_resource(request):
            try:
                values = await body(request)
                value = await run_in_threadpool(resources.configure, request.path_params['identifier'], values)
            except (ValueError, OSError, RuntimeError):
                return response({'error': 'invalid_resource_configuration',
                                 'message': '存储根目录不可用或扫描正在运行，请检查路径和挂载状态。'}, 422)
            await run_in_threadpool(accounts.audit, request.state.user['username'], 'resource_configure',
                                    request.path_params['identifier'], 'storage configuration updated')
            return response({'status': 'saved', 'item': value})

        routes += [Route('/api/admin/runs', runs), Route('/api/admin/runs/{run_id}/logs', logs),
                   Route('/api/admin/runs/{run_id}', run_status), Route('/api/admin/actions/{action}', operation, methods=['POST']),
                   *admin_account_routes(accounts, response, body), Route('/api/admin/overview', overview),
                   Route('/api/admin/resources', resource_settings),
                   Route('/api/admin/resource-requests', resource_requests),
                   Route('/api/admin/resources/{identifier}', configure_resource, methods=['POST'])]
        from .cnki_admin import routes as cnki_admin_routes
        routes += cnki_admin_routes(accounts, response)
    if static.exists():
        routes.append(Mount('/assets', StaticFiles(directory=static / 'assets'), name='assets'))
    routes += [Route('/', shell), Route('/login', shell), Route('/papers/{number}', shell)]
    if interface == 'reader':
        routes += [Route('/register', shell), Route('/account', shell), Route('/favorites', shell)]
    if interface == 'reader':
        routes.append(Route('/authors/{source}/{author_id}', shell))
        routes.append(Route('/developers/ai', shell))
        routes.append(Route('/arxiv/papers/{paper_id:int}', shell))
        routes.append(Route('/cnki/papers/{paper_id:int}', shell))
    if interface == 'admin':
        routes.append(Route('/admin/', shell))
    app = Starlette(routes=routes, lifespan=research_mcp.lifespan if research_mcp else None)
    from .task_origins import enable_task_origins
    enable_task_origins(app,interface)
    app.add_middleware(PublicTextCompression)
    app.add_middleware(Guard)
    if interface == 'reader':
        from .agent import AgentCORS
        app.add_middleware(AgentCORS)
    from .visits import enable_reader_visits
    enable_reader_visits(app,interface)
    app.state.accounts = accounts
    app.state.resources = resources
    return app

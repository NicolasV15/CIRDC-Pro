"""Bounded, version-pinned reading of the configured CNKI cache. Never submits work."""
from html import escape
import re
import sqlite3

import pymysql
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

from .agent_documents import DocumentError, decode_cursor, page_document
from .cnki_resources import BASE_HEADERS, ResourceError, resource_routes

READER_PREFIX = '/api/cnki'
AGENT_PREFIX = '/api/agent/v1/cnki'


def agent_resource_summary(summary, paper_id):
    if not isinstance(summary, dict):
        return summary
    out = dict(summary)
    resources = summary.get('resources')
    if isinstance(resources, dict):
        out['resources'] = dict(resources)
        pdf = resources.get('pdf')
        if isinstance(pdf, dict):
            pdf_out = dict(pdf)
            if pdf_out.get('state') == 'ready':
                base = f'{AGENT_PREFIX}/papers/{paper_id}'
                pdf_out['download_url'] = base + '/files/pdf?download=1'
                pdf_out['resource_url'] = base + '/files/pdf'
            pdf_out.pop('reader_url', None)
            pdf_out.pop('archive_prepare_url', None)
            out['resources']['pdf'] = pdf_out
    return out


def routes(catalog, *, prefix=READER_PREFIX):
    if catalog is None:
        return []
    is_agent = prefix.startswith('/api/agent/v1/')

    def read(paper_id, params):
        paper = catalog.resource_paper(paper_id)
        if not paper:
            raise ResourceError('not_found', 404)
        cursor, version = params.get('cursor'), params.get('version')
        if cursor:
            pinned = decode_cursor(cursor).get('version')
            if version and version != pinned:
                raise DocumentError('cursor_document_mismatch')
            version = pinned
        limit = int(params.get('limit', 12000))
        if not 1000 <= limit <= 48000:
            raise DocumentError('invalid_limit')
        provider = catalog.resources
        try:
            descriptor = provider.document(paper, version)
            document = descriptor.get('document') if descriptor.get('state') == 'ready' else None
            if document is not None:
                version = document['version']
                body = provider.body(paper, version).decode("utf-8")
        except FileNotFoundError:
            document = None
        except ResourceError as exc:
            if exc.code != 'missing_document_body':
                raise
            document = None

        if document is not None:

            def asset(href):
                pattern = rf'/api/cnki/papers/{paper_id}/assets/([A-Za-z0-9_.-]+\?version={re.escape(version)})'
                matched = re.fullmatch(pattern, href)
                if not matched:
                    return None
                return f'{AGENT_PREFIX}/papers/{paper_id}/assets/{matched[1]}' if is_agent else href
        else:
            pdf_doc = provider.pdf_pages(paper, version)
            if not pdf_doc:
                raise ResourceError('content_not_ready', 409)
            version = pdf_doc['version']
            document = {'version': version, 'source': 'cnki_pdf_text', 'toc': pdf_doc['toc'],
                        'assets_total': 0, 'assets_ready': 0}
            sections = []
            for entry in pdf_doc['pages']:
                page, title = entry['page'], entry.get('section')
                heading = f'<h2>{escape(title)}</h2>' if title else ''
                paragraphs = re.split(r'\n\s*\n', entry['text'])
                text = ''.join(f'<p>{escape(para.strip())}</p>' for para in paragraphs if para.strip())
                sections.append(f'<section id="page-{page}" data-page="{page}">{heading}{text}</section>')
            body = ''.join(sections)
            asset = None

        value = page_document({**document, 'html': body}, 'cnki:' + str(paper_id),
                              params.get('format', 'markdown'), cursor, limit, asset_resolver=asset)
        return {**value, 'source': 'cnki', 'document_source': document.get('source'), 'paper_id': str(paper_id),
                'citation': {'paper_id': str(paper_id), 'cnki_id': paper['cnki_id'],
                             'paper_url': f'/cnki/papers/{paper_id}', 'version': version}}

    async def content(request):
        try:
            value = await run_in_threadpool(read, request.path_params['paper_id'], request.query_params)
            return JSONResponse(value, headers={'Cache-Control': 'private, no-store'})
        except ResourceError as error:
            return JSONResponse({'error': error.code}, status_code=error.status)
        except (ValueError, TypeError):
            return JSONResponse({'error': 'invalid_cnki_content_query'}, status_code=422)
        except (OSError, RuntimeError, sqlite3.Error, pymysql.MySQLError):
            return JSONResponse({'error': 'cnki_content_unavailable'}, status_code=503)

    result = [Route(prefix + '/papers/{paper_id:int}/content', content, methods=['GET', 'HEAD'])]
    if is_agent and catalog.config.get('resource_backend', 'local') != 'external':
        from .cnki_acquisition import AGENT_REQUESTS, acquisition_status

        def read_resources(paper_id):
            paper = catalog.resource_paper(paper_id)
            if paper is None:
                raise ResourceError('not_found', 404)
            value = catalog.resources.summary(paper)
            return {
                **agent_resource_summary(value, paper['paper_id']),
                'acquisition': acquisition_status(catalog.config, paper['paper_id'], value, status_prefix=AGENT_REQUESTS),
            }

        async def resources_endpoint(request):
            try:
                value = await run_in_threadpool(read_resources, request.path_params['paper_id'])
                return JSONResponse(value, headers=dict(BASE_HEADERS))
            except ResourceError as error:
                return JSONResponse({'error': error.code}, status_code=error.status, headers=dict(BASE_HEADERS))
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error, pymysql.MySQLError):
                return JSONResponse({'error': 'cnki_resource_unavailable'}, status_code=503, headers=dict(BASE_HEADERS))

        file_endpoint = next(
            route.endpoint for route in resource_routes(catalog, catalog.resources)
            if route.path == '/api/cnki/papers/{paper_id:int}/files/pdf'
        )
        result += [
            Route(prefix + '/papers/{paper_id:int}/resources', resources_endpoint, methods=['GET', 'HEAD']),
            Route(prefix + '/papers/{paper_id:int}/assets/{asset_id}', file_endpoint, methods=['GET', 'HEAD']),
            Route(prefix + '/papers/{paper_id:int}/files/pdf', file_endpoint, methods=['GET', 'HEAD']),
            Route(prefix + '/papers/{paper_id:int}/pdf', file_endpoint, methods=['GET', 'HEAD']),
        ]
    return result

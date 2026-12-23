"""OpenAPI is served from the same distribution as its implementation."""


def specification(capabilities=None):
    from ..compat import env_get
    from . import cnki_acquisition

    def parameter(name, kind='string', location='query', **schema):
        return {'name': name, 'in': location, 'required': location == 'path', 'schema': {'type': kind, **schema}}

    def operation(name, parameters=(), body=None, binary=None):
        response = {'description': 'Result; inspect resource states and completeness.',
                    'content': {binary or 'application/json': {'schema': {'type': 'string', 'format': 'binary'} if binary else {'type': 'object'}}}}
        if binary and binary.startswith('text/'):
            response['content'][binary]['schema'] = {'type': 'string'}
        value = {'operationId': name, 'parameters': list(parameters), 'responses': {'200': response}}
        for code, description in [('401', 'Authentication required'), ('403', 'Access denied'), ('202', 'Pending; follow status_url and Retry-After'), ('404', 'Not indexed or unknown request/version'),
                                  ('409', 'Resource not ready'), ('422', 'Invalid request or cursor'),
                                  ('429', 'Rate limited'), ('503', 'Resource service unavailable')]:
            value['responses'][code] = {'description': description, 'content': {'application/json': {'schema': {'type': 'object'}}}}
        if body:
            value['requestBody'] = {'required': True, 'content': {'application/json': {'schema': body}}}
        return value

    number = parameter('number', location='path', pattern='^[0-9]{1,64}$')
    search = [parameter(k) for k in ('q', 'field', 'sort', 'kind', 'venue', 'venue_tags', 'author_id',
                                    'author_source', 'abstract_state', 'keywords_state', 'cursor')]
    search += [parameter(k, 'integer') for k in ('limit', 'year_from', 'year_to')]
    ensure = {'type': 'object', 'additionalProperties': False, 'properties': {
        'resources': {'type': 'array', 'items': {'type': 'string', 'enum': ['content', 'pdf']},
                      'minItems': 1, 'maxItems': 2, 'uniqueItems': True, 'default': ['content']},
        'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 0},
        'retry': {'type': 'boolean', 'default': False}}}
    spec = {'openapi': '3.1.0', 'info': {'title': 'Siftra Research API', 'version': '1.0.0',
            'description': 'Public access to indexed papers and on-demand resources. GET is read-only. '
                           'Resource requests return durable receipts; follow next_action during bounded backend recovery. No credentials required.'},
            'servers': [{'url': '/api/agent/v1'}], 'security': [], 'paths': {
                '/capabilities': {'get': operation('capabilities')},
                '/ingestion/status': {'get': operation('get_ingestion_status', [
                    parameter('source', enum=['all', 'ieee', 'arxiv', 'cnki'], default='all'),
                    parameter('query'), parameter('venue'), parameter('year', 'integer'),
                    parameter('publication_number', pattern='^[0-9]{1,64}$'),
                ])},
                '/papers': {'get': operation('search_papers', search)},
                '/papers/{number}': {'get': operation('get_paper', [number])},
                '/papers/{number}/ensure': {'post': operation('ensure_resources', [number], ensure)},
                '/requests/{request_id}': {'get': operation('get_request', [parameter('request_id', location='path')])},
                '/papers/{number}/content': {'get': operation('read_content', [number, parameter('version'), parameter('cursor'),
                    parameter('format', enum=['markdown', 'text', 'html'], default='markdown'),
                    parameter('limit', 'integer', minimum=1000, maximum=48000, default=12000)])},
                '/papers/{number}/pdf': {method: operation(('download' if method == 'get' else 'check') + '_pdf', [number], binary='application/pdf')
                                       for method in ('get', 'head')},
                '/papers/{number}/assets/{asset_id}': {'get': operation('read_asset', [number,
                    parameter('asset_id', location='path'), {**parameter('version'), 'required': True}], binary='application/octet-stream')},
                '/skills/siftra-research/SKILL.md': {'get': operation('read_skill', binary='text/markdown')},
                '/skills/siftra-research/references/api.md': {'get': operation('read_skill_reference', binary='text/markdown')},
                '/mcp': {'post': {'operationId': 'research_mcp',
                    'description': 'MCP Streamable HTTP endpoint. Use an MCP client for initialize, tools/list and tools/call.',
                    'requestBody': {'required': True, 'content': {'application/json': {'schema': {'type': 'object',
                        'properties': {'jsonrpc': {'const': '2.0'}, 'method': {'type': 'string'}, 'params': {'type': 'object'}},
                        'required': ['jsonrpc', 'method']}}}},
                    'responses': {'200': {'description': 'MCP JSON-RPC result or error'},
                                  '202': {'description': 'MCP notification accepted'},
                                  '400': {'description': 'Invalid MCP message'},
                                  '413': {'description': 'Request body too large'}}}},
                '/openapi.json': {'get': operation('openapi')}}}
    if capabilities is not None:
        sources = capabilities.get('sources') or {}
        unified_enabled = capabilities.get('unified_search', True)
        arxiv_cfg = sources.get('arxiv') or {}
        arxiv_enabled = bool(arxiv_cfg.get('enabled'))
        arxiv_resources = bool(arxiv_enabled and arxiv_cfg.get('resources_enabled'))
        cnki_cfg = sources.get('cnki') or {}
        cnki_enabled = bool(cnki_cfg.get('enabled'))
        cnki_ensure = bool(cnki_enabled and cnki_cfg.get('ensure'))
    else:
        unified_enabled = True
        arxiv_enabled = bool(env_get('SIFTRA_ARXIV_READER_CONFIG', 'CIRDC_ARXIV_READER_CONFIG'))
        arxiv_resources = False
        cnki_profile = env_get('SIFTRA_CNKI_READER_CONFIG', 'CIRDC_CNKI_READER_CONFIG')
        cnki_enabled = bool(cnki_profile)
        cnki_ensure = bool(cnki_enabled and cnki_acquisition.is_configured(cnki_profile))

    if unified_enabled:
        spec['paths']['/search'] = {'get': operation('search_unified', [parameter(k) for k in (
            'q', 'sources', 'field', 'sort', 'terms', 'venue', 'venue_any', 'category', 'cursor',
            'degree', 'institution', 'advisor', 'major', 'clc', 'has_fulltext')]
            + [parameter(k, 'integer') for k in ('limit', 'year_from', 'year_to')])}

    if arxiv_enabled:
        arxiv_paper_id = parameter('paper_id', 'integer', location='path', minimum=1)
        arxiv_version = parameter('version', 'integer', location='path', minimum=1)
        spec['paths'].update({
            '/arxiv/papers': {'get': operation('search_arxiv', [parameter(k) for k in (
                'q', 'field', 'sort', 'view', 'terms', 'category', 'cursor', 'totals', 'include_dates')]
                + [parameter(k, 'integer') for k in ('limit', 'k', 'year_from', 'year_to')])},
            '/arxiv/overview': {'get': operation('get_arxiv_overview')},
            '/arxiv/resolve': {'get': operation('resolve_arxiv', [parameter('id')])},
            '/arxiv/papers/{paper_id}': {'get': operation('get_arxiv_paper', [arxiv_paper_id])},
            '/arxiv/papers/{paper_id}/versions': {'get': operation('get_arxiv_versions', [arxiv_paper_id])},
        })
        if arxiv_resources:
            retry_body = {'type': 'object', 'additionalProperties': False,
                          'properties': {'retry': {'type': 'boolean', 'default': False}}}
            spec['paths'].update({
                '/arxiv/papers/{paper_id}/versions/{version}/resources': {
                    'get': operation('get_arxiv_resources', [arxiv_paper_id, arxiv_version])},
                '/arxiv/papers/{paper_id}/versions/{version}/content': {
                    'get': operation('read_arxiv_content', [arxiv_paper_id, arxiv_version,
                        parameter('render_id'), parameter('cursor'),
                        parameter('format', enum=['markdown', 'text', 'html'], default='markdown'),
                        parameter('limit', 'integer', minimum=1000, maximum=48000, default=12000)])},
                '/arxiv/papers/{paper_id}/versions/{version}/ensure': {
                    'post': operation('ensure_arxiv_resources', [arxiv_paper_id, arxiv_version], retry_body)},
                '/arxiv/requests/{request_id}': {
                    'get': operation('get_arxiv_request', [parameter('request_id', location='path', pattern='^[0-9a-f]{64}$')])},
            })

    if cnki_enabled:
        paper_id = parameter('paper_id', 'integer', location='path', minimum=1)
        order = parameter('order', 'integer', location='path', minimum=1)
        spec['paths'].update({
            '/cnki/papers': {'get': operation('search_cnki', [parameter(k) for k in (
                'q', 'field', 'sort', 'terms', 'degree', 'institution', 'advisor', 'major', 'clc',
                'has_fulltext', 'cursor')] + [parameter(k, 'integer') for k in ('limit', 'year_from', 'year_to')])},
            '/cnki/overview': {'get': operation('get_cnki_overview')},
            '/cnki/resolve': {'get': operation('resolve_cnki', [parameter('id')])},
            '/cnki/advisors': {'get': operation('get_cnki_advisors', [parameter(k) for k in ('institution', 'q', 'degree')]
                                   + [parameter('limit', 'integer')])},
            '/cnki/papers/{paper_id}': {'get': operation('get_cnki_paper', [paper_id])},
            '/cnki/papers/{paper_id}/references': {'get': operation('get_cnki_references', [paper_id, parameter('version'),
                parameter('offset', 'integer'), parameter('limit', 'integer')])},
            '/cnki/papers/{paper_id}/references/{order}': {'get': operation('get_cnki_reference', [paper_id, order, parameter('version')])},
            '/cnki/papers/{paper_id}/passages': {'get': operation('get_cnki_passages', [paper_id, parameter('q'), parameter('terms'),
                parameter('offset', 'integer'), parameter('limit', 'integer')])},
            '/cnki/papers/{paper_id}/cited-by': {'get': operation('get_cnki_cited_by', [paper_id])},
            '/cnki/papers/{paper_id}/resources': {'get': operation('get_cnki_resources', [paper_id])},
            '/cnki/papers/{paper_id}/content': {'get': operation('read_cnki_content', [paper_id, parameter('version'),
                parameter('cursor'), parameter('format', enum=['markdown', 'text', 'html']),
                parameter('limit', 'integer', minimum=1000, maximum=48000)])},
            '/cnki/papers/{paper_id}/files/pdf': {
                method: operation(('download' if method == 'get' else 'check') + '_cnki_pdf', [paper_id], binary='application/pdf')
                for method in ('get', 'head')},
            '/cnki/papers/{paper_id}/assets/{asset_id}': {'get': operation('read_cnki_asset', [paper_id,
                parameter('asset_id', location='path'), {**parameter('version'), 'required': True}], binary='application/octet-stream')},
        })
        if cnki_ensure:
            retry_body = {'type': 'object', 'additionalProperties': False,
                          'properties': {'retry': {'type': 'boolean', 'default': False}}}
            spec['paths'].update({
                '/cnki/papers/{paper_id}/ensure': {'post': operation('ensure_cnki_resources', [paper_id], retry_body)},
                '/cnki/requests/{request_id}': {'get': operation('get_cnki_request',
                    [parameter('request_id', location='path', pattern='^[A-Za-z0-9_-]{1,128}$')])},
            })
    string = {'type': 'string'}
    nullable_string = {'type': ['string', 'null']}
    integer = {'type': 'integer'}
    def obj(properties, required=()):
        return {'type': 'object', 'properties': properties, 'required': list(required)}
    def ref(name):
        return {'$ref': '#/components/schemas/' + name}
    resource_map = obj({'content': ref('ResourceStatus'), 'pdf': ref('ResourceStatus')})
    spec['components'] = {'schemas': {
        'Job': obj({'id': string, 'kind': string, 'state': string, 'error': nullable_string,
                    'parent_id': string, 'updated': {'type': 'number'}}, ['id', 'kind', 'state']),
        'QueueProgress': obj({
            'queue_state': {'type': 'string', 'enum': ['running', 'queued', 'retry_wait', 'paused', 'circuit_open', 'no_workers', 'stalled']},
            'position': integer, 'ahead_count': integer, 'queue_total': integer,
            'active_workers': integer, 'eta_seconds': {'type': ['integer', 'null']},
            'eta_range_seconds': {'type': ['array', 'null'], 'items': integer},
            'eta_basis': nullable_string, 'eta_sample_size': integer,
            'eta_unavailable_reason': nullable_string, 'sampled_at': {'type': ['number', 'null']},
        }, ['queue_state', 'position', 'ahead_count']),
        'IngestionStatus': obj({
            'api_version': string, 'sampled_at': {'type': 'number'}, 'filters': {'type': 'object'},
            'sources': {'type': 'object'}, 'matches': {'type': 'array', 'items': {'type': 'object'}},
        }, ['sampled_at', 'sources', 'matches']),
        'ResourceStatus': obj({'state': {'type': 'string', 'enum': ['missing', 'pending', 'ready', 'partial', 'unavailable', 'failed']},
            'phase': nullable_string, 'reason': nullable_string, 'retryable': {'type': 'boolean'},
            'retry_after_seconds': integer, 'message': string, 'next_action': {'type': 'string', 'enum': ['wait', 'contact_administrator', 'stop', 'none']},
            'retry_attempts': integer, 'max_retry_attempts': integer, 'next_retry_at': {'type': ['number', 'null']},
            'queue': ref('QueueProgress'),
            'transient': {'type': 'boolean'}, 'source': nullable_string, 'version': nullable_string,
            'url': string, 'media_type': string, 'bytes': {'type': ['integer', 'null']},
            'sha256': nullable_string, 'assets_ready': {'type': ['integer', 'null']},
            'assets_total': {'type': ['integer', 'null']}, 'jobs': {'type': 'array', 'items': ref('Job')}}, ['state', 'jobs']),
        'Receipt': obj({'api_version': string, 'request_id': string, 'number': string, 'resources': resource_map,
            'status_url': string, 'complete': {'type': 'boolean'}, 'pending': {'type': 'boolean'},
            'retry_after_seconds': {'type': ['integer', 'null']}, 'created_at': {'type': 'number'},
            'updated_at': {'type': 'number'}, 'prior_attempts': integer},
            ['request_id', 'number', 'resources', 'status_url', 'complete', 'pending']),
        'ContentPage': obj({'api_version': string, 'number': string, 'version': string, 'source': nullable_string,
            'format': {'type': 'string', 'enum': ['markdown', 'text', 'html']}, 'state': string,
            'sha256': string, 'toc': {'type': 'array', 'items': {'type': 'object'}},
            'content': string, 'blocks': {'type': 'array', 'items': obj({'id': string, 'section_id': nullable_string,
                'content': string}, ['id', 'content'])},
            'assets': {'type': 'array', 'items': obj({'url': string, 'alt': string}, ['url'])},
            'assets_ready': {'type': ['integer', 'null']}, 'assets_total': {'type': ['integer', 'null']},
            'warnings': {'type': 'array', 'items': string}, 'offset': integer, 'total_blocks': integer,
            'next_cursor': nullable_string, 'citation': {'type': 'object'}},
            ['number', 'version', 'source', 'format', 'blocks', 'content', 'next_cursor', 'warnings']),
        'PaperDetail': obj({'paper': {'type': 'object'}, 'resources': resource_map, 'source_url': string}, ['paper', 'resources']),
        'SearchResult': obj({'items': {'type': 'array', 'items': {'type': 'object'}}, 'total': {'type': ['integer', 'null']},
            'next_cursor': nullable_string, 'partial': {'type': 'boolean'}}, ['items']),
        'Capabilities': obj({'authentication': {'const': 'none'}, 'resources': {'type': 'object'},
            'sources': {'type': 'object'},
            'formats': {'type': 'array', 'items': string}, 'limits': {'type': 'object'},
            'openapi_url': string, 'skill_url': string, 'mcp_url': string, 'mcp_transport': {'const': 'streamable-http'},
            'guide_url': string, 'instructions_url': string,
            'scope': {'const': 'indexed_papers_only'}}, ['authentication', 'resources', 'formats', 'limits']),
        'Error': obj({'api_version': string, 'error': string, 'message': string,
            'next_action': {'type': 'string', 'enum': ['wait', 'ensure', 'stop', 'contact_administrator']},
            'retry_after_seconds': integer, 'accepted': {'type': ['boolean', 'null']},
            'request_id': string, 'status_url': string,
            'ingestion_status_url': string, 'ingestion_hint': {'type': 'object'}}, ['error'])}}
    shapes = {'capabilities': 'Capabilities', 'get_ingestion_status': 'IngestionStatus',
              'search_papers': 'SearchResult', 'get_paper': 'PaperDetail',
              'ensure_resources': 'Receipt', 'get_request': 'Receipt', 'read_content': 'ContentPage'}
    for path in spec['paths'].values():
        for op in path.values():
            if op['operationId'] == 'research_mcp':
                continue
            shape = shapes.get(op['operationId'])
            if shape:
                op['responses']['200']['content']['application/json']['schema'] = ref(shape)
            for code in ('401', '403', '404', '409', '422', '429', '503'):
                # A service outage can retain a durable receipt and per-resource errors.
                op['responses'][code]['content']['application/json']['schema'] = {'anyOf': [ref('Error'), ref('Receipt')]} if code == '503' else ref('Error')
            for code in ('429', '503'):
                op['responses'][code]['headers'] = {'Retry-After': {'schema': integer}}
            if op['operationId'] in ('ensure_resources', 'get_request'):
                op['responses']['202']['content']['application/json']['schema'] = ref('Receipt')
                op['responses']['202']['headers'] = {'Retry-After': {'schema': integer, 'description': 'Suggested poll interval in seconds'}}
            elif op['operationId'] in ('ensure_cnki_resources', 'get_cnki_request', 'ensure_arxiv_resources', 'get_arxiv_request'):
                op['responses']['202']['headers'] = {'Retry-After': {'schema': integer, 'description': 'Suggested poll interval in seconds'}}
    return spec

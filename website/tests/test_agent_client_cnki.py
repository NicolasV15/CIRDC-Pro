"""Exercise the standalone helper's CNKI namespace through real local HTTP."""
import json
import os
import subprocess
import sys

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from test_agent_clients import serve
from test_skill_install import SOURCE, load_script


def test_cnki_helper_reads_only_its_namespace_and_preserves_pins():
    calls = []

    async def endpoint(request):
        calls.append((request.method, request.url.path, dict(request.query_params)))
        return JSONResponse({'content': 'Isolated cached thesis', 'version': request.query_params.get('version')})

    module = load_script(SOURCE / 'scripts/siftra_client.py')
    with serve(Starlette(routes=[Route('/api/cnki/{path:path}', endpoint)])) as origin:
        client = module.Client(origin, check_updates=False)
        assert client.cnki_read('1', version='a' * 32, cursor='opaque-pin')['content']
        client.cnki_search('低噪声放大器', degree='doctoral', advisor='导师')
        client.cnki_resolve('CDFD:1024839201.nh')
        client.cnki_paper('1')
        client.cnki_advisors(institution='示例大学')
        client.cnki_references('1', version='b' * 32, order=7)
        client.cnki_resources('1')
        assert calls[0][2]['version'] == 'a' * 32 and calls[0][2]['cursor'] == 'opaque-pin'
        assert calls[1][2]['advisor'] == '导师'
        assert calls[5][1].endswith('/references/7') and calls[5][2]['version'] == 'b' * 32
        assert all(method == 'GET' and path.startswith('/api/cnki/') for method, path, _ in calls)
        for method in ('POST', 'PUT', 'DELETE'):
            with pytest.raises(module.ClientError, match='cnki_read_only'):
                client.request('/papers/1', method=method, prefix=module.CNKI_PREFIX)
        with pytest.raises(module.ClientError):
            client.cnki_paper('../admin')
        with pytest.raises(module.ClientError):
            client.request('/papers/1', prefix='/api/admin')


def test_cnki_cli_dispatches_all_readonly_commands(tmp_path):
    calls = []

    async def endpoint(request):
        calls.append((request.method, request.url.path))
        return JSONResponse({'content': 'Fixture thesis', 'items': [], 'paper': {'paper_id': '1'}})

    with serve(Starlette(routes=[Route('/api/cnki/{path:path}', endpoint)])) as origin:
        commands = [('cnki-search', 'LNA'), ('cnki-resolve', 'CDFD:1024839201.nh'), ('cnki-paper', '1'),
                    ('cnki-advisors', '--institution', '示例大学'), ('cnki-references', '1'),
                    ('cnki-resources', '1'), ('cnki-read', '1', '--version', 'a' * 32)]
        for command in commands:
            result = subprocess.run([sys.executable, '-I', str(SOURCE / 'scripts/siftra_client.py'),
                '--base-url', origin, *command], capture_output=True, text=True, timeout=15,
                env={**os.environ, 'SIFTRA_SKILL_UPDATE_CHECK': '0'})
            assert result.returncode == 0, result.stdout + result.stderr
            assert json.loads(result.stdout)['http_status'] == 200
    assert len(calls) == len(commands) and all(method == 'GET' for method, _ in calls)

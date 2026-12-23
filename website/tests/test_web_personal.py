"""Self-registration, synced preferences, favorites and favorite archives."""
import hashlib
import io
import json
import sqlite3
import time
import zipfile

import pytest

pytest.importorskip('argon2', reason='Install the web extra')
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import siftra.web.app as web_app
from siftra.web.app import create_app
from siftra.web.auth import Accounts
from siftra.web.personal import ARCHIVE_SECONDS, Directory
from siftra.web.settings import connect
from test_web import website as website  # noqa: F401 - shared fixture
from test_cnki_reader import cnki_catalog as cnki_catalog  # noqa: PLC0414
from test_cnki_resources_web import reading as reading  # noqa: PLC0414

ORIGIN = 'http://testserver'


def pdf(label):
    return b'%PDF-1.7\n% test material, not a paper: ' + label.encode() + b'\n%%EOF\n'


IEEE = {'100': 'RF study', '101': 'Same title', '102': 'Restricted copy', '103': 'Same title', '104': 'No file',
        '105': 'Not a PDF', '106': 'Broken stream'}
ARXIV = {'7': {'arxiv_id': '2402.08954', 'title': 'Two versions', 'versions': [{'version': 1}, {'version': 2}]},
         '8': {'arxiv_id': 'hep-th/9901001', 'title': 'Old identifier', 'versions': [{'version': 1}]}}


class Catalogs(Directory):
    calls = []

    def ieee(self, numbers):
        return {n: {'title': IEEE[n], 'year': 2025} for n in numbers if n in IEEE}

    def arxiv(self, paper_id):
        paper = ARXIV.get(paper_id)
        return {'paper_id': paper_id, **paper} if paper else None

    def pdf_route(self, source, paper_id, version):
        if source == 'ieee':
            return None if paper_id == '104' else f'/api/resources/test/{paper_id}.pdf'
        return f'/api/arxiv/papers/{paper_id}/versions/{version}/files/pdf'


class Provider:
    """Read-only cache routes standing in for a registered provider; every byte here is test material."""
    ensure_calls = 0

    def routes(self):
        async def ieee(request):
            number = request.path_params['number']
            if number == '102':
                return JSONResponse({'error': 'restricted'}, 403)
            if number == '105':
                return Response(b'<html>not a pdf</html>', media_type='text/html')
            if number == '106':
                async def broken():
                    yield b'%PDF-1.7 partial'
                    raise OSError('read interrupted')
                return StreamingResponse(broken(), media_type='application/pdf')
            return Response(pdf('ieee ' + number), media_type='application/pdf')

        async def arxiv(request):
            pid, version = request.path_params['paper_id'], int(request.path_params['version'])
            if pid == '8':
                return JSONResponse({'error': 'demo_resource_not_packaged'}, 404)
            return Response(pdf(f'arxiv {pid} v{version}'), media_type='application/pdf')

        def ensure(request):
            Provider.ensure_calls += 1
            return JSONResponse({'state': 'queued'}, 202)

        return [Route('/api/resources/test/{number}.pdf', ieee),
                Route('/api/arxiv/papers/{paper_id}/versions/{version}/files/pdf', arxiv),
                Route('/api/arxiv/papers/{paper_id}/versions/{version}/ensure', ensure, methods=['POST'])]

    def attach(self, items):
        pass


@pytest.fixture
def site(website, monkeypatch):
    monkeypatch.setattr(web_app, 'SiteDirectory', lambda *args: Catalogs())
    Provider.ensure_calls = 0
    return create_app(website, resource_providers=Provider(), reader_auth='public')


def register(client, name, password='fixture-password-1'):
    """Register as a new visitor: any earlier session cookie is dropped first."""
    client.cookies.clear()
    csrf = client.get('/api/auth/session?prepare=1').json()['csrf']
    r = client.post('/api/auth/register', json={'username': name, 'password': password},
                    headers={'Origin': ORIGIN, 'X-CSRF-Token': csrf})
    return r, {'Origin': ORIGIN, 'X-CSRF-Token': r.json().get('csrf', '')}


def test_registration_creates_a_signed_in_reader_without_forced_password_change(site):
    with TestClient(site) as client:
        r, headers = register(client, 'reader-one')
        assert r.status_code == 200
        assert r.json()['user'] == {**r.json()['user'], 'username': 'reader-one', 'role': 'reader', 'must_change': False}
        assert client.get('/api/auth/session').json()['user']['username'] == 'reader-one'
        assert client.get('/api/me/settings').status_code == 200
        assert client.post('/api/auth/logout', headers=headers).status_code == 200
        assert client.get('/api/me/settings').status_code == 401
        assert register(client, 'reader-one')[0].json()['error'] == 'username_taken'
        assert register(client, 'Bad Name')[0].status_code == 422
        assert register(client, 'shortpw', 'short')[0].status_code == 422
    rows = {r['username']: r for r in site.state.accounts.list()}
    assert rows['reader-one']['origin'] == 'self' and rows['reader-one']['role'] == 'reader'


def test_registration_is_rate_limited_per_address_and_closed_for_private_readers(site, website):
    with TestClient(site) as client:
        statuses = [register(client, f'user-{i}')[0].status_code for i in range(6)]
    assert statuses == [200, 200, 200, 200, 200, 429]
    required = create_app(website, reader_auth='required')
    with TestClient(required) as client:
        assert client.get('/api/auth/session').json()['registration'] is False
        assert client.post('/api/auth/register', json={}, headers={'Origin': ORIGIN}).status_code in (401, 404)


def test_existing_account_store_migrates_repeatably_and_keeps_accounts(website):
    with sqlite3.connect(connect('accounts.sqlite').execute('PRAGMA database_list').fetchone()[2]) as db:
        db.executescript('''
            CREATE TABLE users(username TEXT PRIMARY KEY,password_hash TEXT NOT NULL,role TEXT NOT NULL,
              active INTEGER NOT NULL DEFAULT 1,must_change INTEGER NOT NULL DEFAULT 1,created REAL NOT NULL);
            INSERT INTO users VALUES('legacy','hash-kept','admin',1,0,1.0);''')
    for _ in range(2):
        accounts = Accounts()
    with accounts.db() as db:
        row = dict(db.execute('SELECT * FROM users WHERE username=?', ('legacy',)).fetchone())
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert row['password_hash'] == 'hash-kept' and row['role'] == 'admin' and row['origin'] == 'admin'
    assert {'user_settings', 'favorites', 'archives', 'signups', 'sessions', 'audit'} <= tables


def test_settings_are_per_account_validated_and_merged(site):
    with TestClient(site) as alice, TestClient(site) as bob:
        _, a = register(alice, 'alice')
        _, b = register(bob, 'bob')
        assert alice.get('/api/me/settings').json()['settings'] == {
            'theme': None, 'theme_pair': None, 'language': None, 'font': None,
            'image_backdrop': None, 'updated': None,
        }
        assert alice.put(
            '/api/me/settings',
            json={
                'theme': 'system', 'theme_pair': 'paper:forest', 'language': 'en',
                'font': 'sans', 'image_backdrop': 'auto',
            },
            headers=a,
        ).status_code == 200
        merged = alice.put('/api/me/settings', json={'language': 'zh'}, headers=a).json()['settings']
        assert (merged['theme'], merged['theme_pair'], merged['font'], merged['language'], merged['image_backdrop']) == (
            'system', 'paper:forest', 'sans', 'zh', 'auto',
        )
        assert alice.put('/api/me/settings', json={'font': 'system'}, headers=a).json()['settings']['font'] == 'system'
        assert alice.put(
            '/api/me/settings', json={'image_backdrop': '#1A2b3C'}, headers=a
        ).json()['settings']['image_backdrop'] == '#1a2b3c'
        for valid_backdrop in ('white', 'gray', 'dark', 'auto'):
            assert alice.put(
                '/api/me/settings', json={'image_backdrop': valid_backdrop}, headers=a
            ).json()['settings']['image_backdrop'] == valid_backdrop
        assert alice.put('/api/me/settings', json={'theme': 'neon'}, headers=a).status_code == 422
        assert alice.put('/api/me/settings', json={'theme_pair': 'graphite:paper'}, headers=a).status_code == 422
        assert alice.put('/api/me/settings', json={'theme_pair': 'paper:slate'}, headers=a).status_code == 422
        assert alice.put('/api/me/settings', json={'theme_pair': 'paper'}, headers=a).status_code == 422
        assert alice.put('/api/me/settings', json={'font': 'comic'}, headers=a).status_code == 422
        for bad_backdrop in ('#fff', 'rgb(0,0,0)', '#12345g', 'sepia', 123):
            assert alice.put('/api/me/settings', json={'image_backdrop': bad_backdrop}, headers=a).status_code == 422
        assert alice.put('/api/me/settings', json={}, headers=a).status_code == 422
        assert alice.put('/api/me/settings', json={'theme': 'paper'}, headers={'Origin': ORIGIN}).status_code == 403
        assert alice.put('/api/me/settings', json={'theme': 'paper'},
                         headers={'X-CSRF-Token': a['X-CSRF-Token']}).status_code == 403
        assert bob.get('/api/me/settings').json()['settings']['theme'] is None
        assert bob.get('/api/me/settings').json()['settings']['theme_pair'] is None
        assert bob.get('/api/me/settings').json()['settings']['font'] is None
        assert bob.get('/api/me/settings').json()['settings']['image_backdrop'] is None
        assert alice.get('/api/me/settings').json()['settings']['language'] == 'zh'


def test_theme_and_font_ids_match_the_frontend_catalog():
    import re
    from pathlib import Path
    from siftra.web.personal import DARK_THEMES, FONTS, LIGHT_THEMES, THEMES
    source = (Path(__file__).parents[1] / 'web/src/themeCatalog.ts').read_text()
    theme_block = re.search(r'export const themeSpecs=\[(.*?)\] as const;', source, re.S).group(1)
    font_block = re.search(r'export const fontSpecs=\[(.*?)\] as const;', source, re.S).group(1)
    light = set(re.findall(r"id:'([a-z-]+)'[^}]*scheme:'light'", theme_block))
    dark = set(re.findall(r"id:'([a-z-]+)'[^}]*scheme:'dark'", theme_block))
    assert LIGHT_THEMES == light and DARK_THEMES == dark
    assert THEMES == {'system', *light, *dark}
    assert FONTS == set(re.findall(r"id:'([a-z-]+)'", font_block))


def test_favorites_are_verified_versioned_idempotent_and_private(site):
    with TestClient(site) as alice, TestClient(site) as bob:
        _, a = register(alice, 'alice')
        _, b = register(bob, 'bob')
        items = [{'source': 'ieee', 'paper_id': '100'}, {'source': 'arxiv', 'paper_id': '7', 'version': 1},
                 {'source': 'arxiv', 'paper_id': '7', 'version': 2}]
        state = alice.post('/api/me/favorites', json={'items': items}, headers=a).json()['items']
        assert set(state) == {'ieee:100', 'arxiv:7:1', 'arxiv:7:2'} and all(state.values())
        assert alice.post('/api/me/favorites', json={'items': items[:1]}, headers=a).json()['items'] == {'ieee:100': state['ieee:100']}
        assert alice.post('/api/me/favorites', json={'items': [{'source': 'ieee', 'paper_id': '999'}]}, headers=a).status_code == 404
        assert alice.post('/api/me/favorites', json={'items': [{'source': 'arxiv', 'paper_id': '7', 'version': 9}]}, headers=a).status_code == 404
        assert alice.post('/api/me/favorites', json={'items': [{'source': 'arxiv', 'paper_id': '7'}]}, headers=a).status_code == 422
        latest = alice.post('/api/me/favorites', json={'items': [{'source': 'arxiv', 'paper_id': '8', 'version': 'latest'}]},
                            headers=a).json()['items']
        assert list(latest) == ['arxiv:8:1']
        alice.post('/api/me/favorites/remove', json={'ids': list(latest.values())}, headers=a)
        assert alice.post('/api/me/favorites', json={'items': [{'source': 'ieee', 'paper_id': '100', 'user': 'bob'}]},
                          headers={'Origin': ORIGIN}).status_code == 403
        listed = alice.get('/api/me/favorites?limit=2').json()
        assert [i['version'] for i in listed['items']] == [2, 1] and listed['next_cursor']
        assert listed['counts'] == {'ieee': 1, 'arxiv': 2} and listed['total'] == 3
        rest = alice.get('/api/me/favorites?limit=2&cursor=' + str(listed['next_cursor'])).json()
        assert [i['identifier'] for i in rest['items']] == ['100'] and rest['next_cursor'] is None
        assert [i['source'] for i in alice.get('/api/me/favorites?source=ieee').json()['items']] == ['ieee']
        versions = alice.get('/api/me/favorites/state?keys=arxiv:7,ieee:101').json()['items']
        assert versions['arxiv:7']['versions'] == {'1': state['arxiv:7:1'], '2': state['arxiv:7:2']} and versions['ieee:101'] is None
        # Another user sees nothing and cannot remove or read someone else's favorites.
        assert bob.get('/api/me/favorites').json()['total'] == 0
        assert bob.post('/api/me/favorites/remove', json={'ids': list(state.values())}, headers=b).json()['removed'] == 0
        assert bob.post('/api/me/archives', json={'ids': [state['ieee:100']]}, headers=b).status_code == 404
        assert alice.post('/api/me/favorites/remove', json={'ids': [state['arxiv:7:1']]}, headers=a).json()['removed'] == 1
        assert alice.get('/api/me/favorites').json()['counts'] == {'ieee': 1, 'arxiv': 1}


def test_unreadable_favorites_are_kept_with_their_status(site):
    with TestClient(site) as client:
        _, headers = register(client, 'keeper')
        client.post('/api/me/favorites', json={'items': [{'source': 'arxiv', 'paper_id': '7', 'version': 2},
                                                         {'source': 'ieee', 'paper_id': '101'}]}, headers=headers)
        ARXIV['7']['versions'] = [{'version': 1}]
        IEEE.pop('101')
        try:
            items = {i['identifier']: i for i in client.get('/api/me/favorites').json()['items']}
        finally:
            ARXIV['7']['versions'] = [{'version': 1}, {'version': 2}]
            IEEE['101'] = 'Same title'
        assert items['2402.08954']['status'] == 'version_missing' and items['2402.08954']['version'] == 2
        assert items['101']['status'] == 'paper_missing' and items['101']['title'] == 'Same title'


def favorites(client, headers, entries):
    state = client.post('/api/me/favorites', json={'items': entries}, headers=headers).json()['items']
    return list(state.values())


def test_cnki_archives_obey_reader_guard_and_package_favorites(website, reading, tmp_path, monkeypatch):
    catalog, _, bundle, _ = reading
    profile = tmp_path / 'reader.json'
    profile.write_text(json.dumps(catalog.config))
    monkeypatch.setenv('SIFTRA_CNKI_READER_CONFIG', str(profile))
    app = create_app(website, resource_providers=Provider(), reader_auth='public')
    endpoint = '/api/resources/cnki/archives'
    same_origin = {'Origin': ORIGIN}
    with TestClient(app) as client:
        assert client.post(endpoint, json={'paper_ids': [1]}).status_code == 403
        assert client.post('/api/resources/cnki/papers/1/pdf', headers=same_origin).status_code == 405
        data = b'{"paper_ids":[1]}'
        limit = 65536
        assert client.post(endpoint, content=data.ljust(limit + 1), headers=same_origin).status_code == 413
        assert client.post(endpoint, content=iter([data, b' ' * limit]), headers=same_origin).status_code == 413
        anonymous = client.post(endpoint, content=data.ljust(limit), headers=same_origin)
        assert anonymous.status_code == 200 and anonymous.json()['ready'] == 1
        assert client.get(anonymous.json()['download_href']).status_code == 200
        _, headers = register(client, 'thesis-reader')
        assert client.post(endpoint, json={'paper_ids': [1]}, headers=same_origin).json()['error'] == 'csrf_rejected'
        ids = favorites(client, headers, [{'source': 'cnki', 'paper_id': '1'}, {'source': 'cnki', 'paper_id': '2'}])
        listed = client.get('/api/me/favorites?source=cnki').json()
        assert listed['counts']['cnki'] == 2
        assert all(item['source'] == 'cnki' for item in listed['items'])
        prepared = client.post('/api/me/archives', json={'ids': ids, 'filenames': {str(ids[0]): '学位论文.pdf'}},
                               headers=headers)
        assert prepared.status_code == 201
        result = prepared.json()
        assert result['files'] == [{'id': ids[0], 'filename': '学位论文.pdf'}]
        assert result['skipped'] == [{'id': ids[1], 'reason': 'missing'}]
        downloaded = client.get(result['archive']['href'])
        assert downloaded.status_code == 200
        with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
            assert archive.namelist() == ['学位论文.pdf']
            assert archive.read('学位论文.pdf') == (bundle / 'original/paper.pdf').read_bytes()


def test_archive_combines_sources_and_versions_with_exact_bytes_and_explicit_skips(site):
    with TestClient(site) as client:
        _, headers = register(client, 'zipper')
        ids = favorites(client, headers, [{'source': 'ieee', 'paper_id': n} for n in ('100', '101', '102', '103', '104', '105')]
                        + [{'source': 'arxiv', 'paper_id': '7', 'version': v} for v in (1, 2)]
                        + [{'source': 'arxiv', 'paper_id': '8', 'version': 1}])
        names = {str(i): 'Same title.pdf' for i in ids}
        names[str(ids[0])] = '../escape.pdf'
        r = client.post('/api/me/archives', json={'ids': ids, 'filenames': names}, headers=headers)
        assert r.status_code == 201
        value = r.json()
        reasons = {s['id']: s['reason'] for s in value['skipped']}
        assert reasons == {ids[2]: 'restricted', ids[4]: 'missing', ids[5]: 'unreadable', ids[8]: 'not_packaged'}
        archive = client.get(value['archive']['href'])
        assert archive.status_code == 200 and archive.headers['cache-control'] == 'private, no-store'
        with zipfile.ZipFile(io.BytesIO(archive.content)) as package:
            files = {name: package.read(name) for name in package.namelist()}
        assert sorted(files) == ['Same title (2).pdf', 'Same title (3).pdf', 'Same title (4).pdf', 'Same title.pdf',
                                 'ieee_100.pdf']
        expected = {pdf(label) for label in ('ieee 100', 'ieee 101', 'ieee 103', 'arxiv 7 v1', 'arxiv 7 v2')}
        assert {hashlib.sha256(v).hexdigest() for v in files.values()} == {hashlib.sha256(v).hexdigest() for v in expected}
        assert Provider.ensure_calls == 0
        # A signed-out or different session cannot fetch the archive.
        client.post('/api/auth/logout', headers=headers)
        assert client.get(value['archive']['href']).status_code == 401
        _, other = register(client, 'someone')
        assert client.get(value['archive']['href']).status_code == 404


def test_archive_limits_empty_results_and_interrupted_reads(site):
    with TestClient(site) as client:
        _, headers = register(client, 'limits')
        missing = favorites(client, headers, [{'source': 'ieee', 'paper_id': '104'}])
        r = client.post('/api/me/archives', json={'ids': missing}, headers=headers)
        assert r.status_code == 200 and r.json()['archive'] is None and r.json()['skipped'][0]['reason'] == 'missing'
        assert client.post('/api/me/archives', json={'ids': list(range(1, 102))}, headers=headers).json()['error'] == 'too_many_archive_items'
        assert client.post('/api/me/archives', json={'ids': missing * 101}, headers=headers).status_code == 200
        broken = favorites(client, headers, [{'source': 'ieee', 'paper_id': '106'}, {'source': 'ieee', 'paper_id': '100'}])
        r = client.post('/api/me/archives', json={'ids': broken}, headers=headers)
        assert r.status_code == 500 and r.json()['error'] == 'archive_failed'
    folder = connect('accounts.sqlite').execute('PRAGMA database_list').fetchone()[2].rsplit('/', 1)[0] + '/archives'
    import os
    assert os.listdir(folder) == []


def test_archives_expire_and_are_removed(site):
    with TestClient(site) as client:
        _, headers = register(client, 'expiry')
        ids = favorites(client, headers, [{'source': 'ieee', 'paper_id': '100'}])
        first = client.post('/api/me/archives', json={'ids': ids}, headers=headers).json()['archive']
        assert client.delete(first['href'], headers=headers).status_code == 200
        assert client.get(first['href']).status_code == 404
        second = client.post('/api/me/archives', json={'ids': ids}, headers=headers).json()['archive']
        with site.state.accounts.db() as db:
            path = db.execute('SELECT path FROM archives WHERE id=?', (second['id'],)).fetchone()['path']
            db.execute('UPDATE archives SET expires=?', (time.time() - 1,))
        assert client.get(second['href']).status_code == 404
        import os
        assert not os.path.exists(path)
        assert ARCHIVE_SECONDS == 3600


def test_site_directory_accepts_existing_provider_pdf_media_type():
    class Resources:
        def attach(self, items):
            items[0]['resources'] = [
                {'kind': 'pdf-acquisition', 'href': '/api/content/100/pdf'},
                {'media_type': 'application/pdf', 'href': '/api/resources/local-library/100'}]
    directory = web_app.SiteDirectory(None, Resources(), None)
    assert directory.pdf_route('ieee', '100', None) == '/api/resources/local-library/100'


def test_site_directory_and_personal_batch_verify_and_annotate(reading):
    from siftra.web.personal import LATEST, Personal

    cnki_catalog_fixture, _, _, _ = reading
    # Real cnki.Catalog.papers_by_ids batches lookup in one query and skips missing/invalid ids.
    batched_cnki = cnki_catalog_fixture.papers_by_ids(['1', '2', '999', '1', 'bad'])
    assert set(batched_cnki) == {'1', '2'}
    assert batched_cnki['1']['cnki_id'].startswith('CDFD:')
    assert cnki_catalog_fixture.papers_by_ids([]) == {}

    # SiteDirectory delegates to papers_by_ids when present, falls back cleanly when absent, and handles None.
    assert web_app.SiteDirectory(None, None, None, None).arxiv_many(['7']) == {}
    assert web_app.SiteDirectory(None, None, None, None).cnki_many(['1']) == {}

    class BatchArxiv:
        def __init__(self):
            self.calls = []

        def papers_by_ids(self, ids):
            self.calls.append(list(ids))
            return {pid: {'paper_id': pid, **ARXIV[pid]} for pid in ids if pid in ARXIV}

        def paper(self, **kw):
            pytest.fail('SiteDirectory.arxiv_many should use papers_by_ids when available')

    class SingleOnlyCatalog:
        def __init__(self):
            self.calls = []

        def paper(self, paper_id=None):
            self.calls.append(paper_id)
            return {'paper_id': paper_id, 'cnki_id': f'CDFD:{paper_id}', 'title': f'T{paper_id}'} if paper_id == '1' else None

    batch_arxiv = BatchArxiv()
    single_cnki = SingleOnlyCatalog()
    site_dir = web_app.SiteDirectory(None, None, batch_arxiv, single_cnki)
    assert set(site_dir.arxiv_many(['7', '8', '7', 'invalid'])) == {'7', '8'}
    assert batch_arxiv.calls == [['7', '8']]
    assert set(site_dir.cnki_many(['1', '2', '1'])) == {'1'}
    assert single_cnki.calls == ['1', '2']

    # Personal.verify and Personal.annotate prefer arxiv_many / cnki_many and isolate catalog errors.
    class BatchDirectory(Directory):
        def __init__(self, *, fail_arxiv=False, fail_cnki=False):
            self.arxiv_calls = []
            self.cnki_calls = []
            self.fail_arxiv = fail_arxiv
            self.fail_cnki = fail_cnki

        def ieee(self, numbers):
            return {n: {'title': IEEE[n], 'year': 2025} for n in numbers if n in IEEE}

        def arxiv(self, paper_id):
            pytest.fail('Personal should call arxiv_many instead of arxiv when available')

        def cnki(self, paper_id):
            pytest.fail('Personal should call cnki_many instead of cnki when available')

        def arxiv_many(self, paper_ids):
            self.arxiv_calls.append(list(paper_ids))
            if self.fail_arxiv:
                raise RuntimeError('arxiv_down')
            return {pid: {'paper_id': pid, **ARXIV[pid]} for pid in paper_ids if pid in ARXIV}

        def cnki_many(self, paper_ids):
            self.cnki_calls.append(list(paper_ids))
            if self.fail_cnki:
                raise RuntimeError('cnki_down')
            return {pid: {'paper_id': pid, 'cnki_id': f'CDFD:{pid}', 'title': f'Updated {pid}', 'degree_year': 2024}
                    for pid in paper_ids if pid == '1'}

        def pdf_route(self, source, paper_id, version):
            return None

    batch_dir = BatchDirectory()
    personal = Personal(None, batch_dir)
    verified = personal.verify([
        ('ieee', '100', 0),
        ('arxiv', '7', 1),
        ('arxiv', '7', LATEST),
        ('cnki', '1', 0),
    ])
    assert verified == [
        ('ieee', '100', 0, '100', 'RF study', 2025),
        ('arxiv', '7', 1, '2402.08954', 'Two versions', 2024),
        ('arxiv', '7', 2, '2402.08954', 'Two versions', 2024),
        ('cnki', '1', 0, 'CDFD:1', 'Updated 1', 2024),
    ]
    assert batch_dir.arxiv_calls == [['7']]
    assert batch_dir.cnki_calls == [['1']]

    rows = [
        {'source': 'arxiv', 'paper_id': '7', 'version': 1, 'title': 'Old'},
        {'source': 'arxiv', 'paper_id': '7', 'version': 9, 'title': 'Old'},
        {'source': 'arxiv', 'paper_id': '99', 'version': 1, 'title': 'Missing'},
        {'source': 'cnki', 'paper_id': '1', 'version': 0, 'title': 'Old CNKI'},
        {'source': 'cnki', 'paper_id': '2', 'version': 0, 'title': 'Missing CNKI'},
    ]
    personal.annotate(rows)
    assert batch_dir.arxiv_calls == [['7'], ['7', '99']]
    assert batch_dir.cnki_calls == [['1'], ['1', '2']]
    assert rows[0]['status'] == 'ok' and rows[0]['title'] == 'Two versions' and rows[0]['latest_version'] == 2
    assert rows[1]['status'] == 'version_missing'
    assert rows[2]['status'] == 'paper_missing'
    assert rows[3]['status'] == 'ok' and rows[3]['title'] == 'Updated 1'
    assert rows[4]['status'] == 'paper_missing'

    # Failure in one batch catalog marks only that source unavailable.
    failing = Personal(None, BatchDirectory(fail_arxiv=True))
    mixed_rows = [
        {'source': 'arxiv', 'paper_id': '7', 'version': 1, 'title': 'Old'},
        {'source': 'cnki', 'paper_id': '1', 'version': 0, 'title': 'Old CNKI'},
    ]
    failing.annotate(mixed_rows)
    assert mixed_rows[0]['status'] == 'unavailable'
    assert mixed_rows[1]['status'] == 'ok' and mixed_rows[1]['title'] == 'Updated 1'

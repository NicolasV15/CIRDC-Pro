"""Synthetic reading bundles served through the real read-only CNKI routes."""
import hashlib
import io
import json
import os
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pymupdf as fitz
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient
from test_cnki_reader import cnki_catalog as cnki_catalog  # noqa: PLC0414 - pytest fixture re-export

from siftra.web import cnki, cnki_resources
from siftra.web.cnki_bundle.builder import build_bundle, safe_item_key

ARCHIVES = '/api/resources/cnki/archives'


def _pdf(path):
    with fitz.open() as pdf:
        for _ in range(3):
            page = pdf.new_page(width=200, height=240)
            page.insert_text((20, 30), 'Synthetic PDF')
        pdf.set_toc([[1, 'Introduction', 2]])
        pdf.save(path)


@pytest.fixture
def reading(cnki_catalog, tmp_path):
    source, output, raw = tmp_path / 'p.pdf', tmp_path / 'mineru', tmp_path / 'raw'
    _pdf(source)
    output.mkdir()
    blocks = [{'type': 'text', 'page_idx': 1, 'text': 'Introduction', 'text_level': 1},
              {'type': 'text', 'page_idx': 1, 'text': r'A formula $x+1$ and [1].'},
              {'type': 'image', 'page_idx': 1, 'bbox': [0, 0, 500, 500], 'image_caption': ['Synthetic image']}]
    (output / 'content_list.json').write_text(json.dumps(blocks))
    paper = {'cnki_id': 'CDFD:1024839201.nh', 'paper_id': 1}
    result = build_bundle(source, raw, paper, mineru_output=output)
    provider = cnki_resources.LocalBundleProvider(raw)
    cnki_catalog.resources = provider
    cnki_catalog.config['raw_root'] = str(raw)
    target = Path(result['bundle'])
    return cnki_catalog, provider, target, result['manifest']['active_render_id']


def _rehash(target, version, relative, data):
    path = target / 'derived' / version / relative
    path.write_bytes(data)
    manifest = json.loads((target / 'manifest.json').read_text())
    manifest['renders'][version][relative] = hashlib.sha256(data).hexdigest()
    (target / 'manifest.json').write_text(json.dumps(manifest))


def _snapshot(path):
    return {str(p.relative_to(path)): (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in path.rglob('*') if p.is_file()}


def test_ready_bundle_document_body_assets_pdf_headers_ranges_and_gets_never_write(reading, monkeypatch, tmp_path):
    catalog, _provider, target, version = reading
    import subprocess

    import requests
    def forbidden(*a, **k):
        pytest.fail('A GET attempted acquisition or a subprocess')
    monkeypatch.setattr(subprocess, 'run', forbidden)
    monkeypatch.setattr(requests.Session, 'request', forbidden)
    before = _snapshot(tmp_path)
    with TestClient(Starlette(routes=cnki.routes(catalog))) as client:
        state = client.get('/api/cnki/papers/1/resources').json()
        assert state['state'] == 'ready' and state['reading_ready']
        assert state['resources']['pdf']['reader_url'] == '/api/cnki/papers/1/pdf/reader'
        assert state['resources']['pdf']['archive_prepare_url'] == ARCHIVES
        doc = client.get('/api/cnki/papers/1/document').json()['document']
        assert doc['version'] == version and doc['toc'][0]['title'] == 'Introduction'
        assert str(target) not in json.dumps(doc)
        body = client.get(doc['body_url'])
        assert body.status_code == 200 and 'data-copy-tex="x+1"' in body.text and 'data-citation-order="1"' in body.text
        assert body.headers['cache-control'] == 'private, max-age=31536000, immutable'
        assert client.get(doc['body_url'], headers={'If-None-Match': body.headers['etag']}).status_code == 304
        asset = client.get('/api/cnki/papers/1/assets/fig_0001.png', params={'version': version})
        assert asset.status_code == 200 and asset.content.startswith(b'\x89PNG')
        assert asset.headers['content-type'] == 'image/png'
        pdf = client.get('/api/cnki/papers/1/files/pdf')
        assert pdf.status_code == 200 and pdf.content.startswith(b'%PDF-')
        assert pdf.headers['content-type'] == 'application/pdf' and pdf.headers['content-disposition'].startswith('inline;')
        partial = client.get('/api/cnki/papers/1/files/pdf', headers={'Range': 'bytes=0-9'})
        assert partial.status_code == 206 and partial.content == pdf.content[:10]
        assert partial.headers['content-range'].startswith('bytes 0-9/')
        assert client.get('/api/cnki/papers/1/files/pdf', headers={'Range': 'bytes=-10'}).content == pdf.content[-10:]
        head = client.head('/api/cnki/papers/1/files/pdf')
        assert head.status_code == 200 and head.content == b'' and int(head.headers['content-length']) == len(pdf.content)
        alias = state['resources']['pdf']['resource_url']
        assert alias == '/api/resources/cnki/papers/1/pdf'
        alias_pdf = client.get(alias)
        assert alias_pdf.content == pdf.content
        for response, status, length in ((alias_pdf, 200, len(pdf.content)),
                                         (client.head(alias), 200, len(pdf.content)),
                                         (client.get(alias, headers={'Range': 'bytes=0-9'}), 206, 10),
                                         (client.head(alias, headers={'Range': 'bytes=0-9'}), 206, 10)):
            assert response.status_code == status
            assert response.headers['content-type'] == 'application/pdf'
            assert response.headers['accept-ranges'] == 'bytes'
            assert int(response.headers['content-length']) == length
            for header, value in cnki_resources.BASE_HEADERS.items():
                assert response.headers[header] == value
        assert client.post(alias).status_code == 405
        assert client.get('/api/cnki/papers/1/files/pdf?download=1').headers['content-disposition'].startswith('attachment;')
        for bad_range in ('bytes=99999999-', 'bytes=1-0', 'bytes=0-1,4-5', 'bytes=-0'):
            assert client.get('/api/cnki/papers/1/files/pdf', headers={'Range': bad_range}).status_code == 416
        reader = client.get('/api/cnki/papers/1/pdf/reader')
        assert reader.status_code == 200 and 'object-src' in reader.headers['content-security-policy'] and '<script' not in reader.text
        for response in (body, asset, pdf, reader, head):
            assert response.headers['x-content-type-options'] == 'nosniff'
            assert "frame-ancestors 'self'" in response.headers['content-security-policy']
        for suffix in ('resources', 'document', 'body', 'assets/fig_0001.png', 'files/pdf', 'pdf/reader'):
            assert client.post('/api/cnki/papers/1/' + suffix).status_code == 405
        assert client.get('/api/cnki/papers?has_fulltext=1').json()['total'] == 1
        assert client.get('/api/cnki/papers?has_fulltext=0').json()['total'] == 2
        overview = client.get('/api/cnki/overview').json()
        assert overview['fulltext_ready_total'] == overview['fulltext_ready'] == 1
        assert overview['papers_total'] == overview['indexed'] == 3
        detail = client.get('/api/cnki/papers/1').json()['paper']
        assert detail['has_document'] and detail['has_fulltext'] and detail['abstract_state'] == 'pending'
    assert _snapshot(tmp_path) == before


@pytest.fixture
def archive_site(reading, tmp_path, monkeypatch):
    monkeypatch.setenv('SIFTRA_WEB_STATE', str(tmp_path / 'web'))
    return Starlette(routes=cnki.routes(reading[0])), tmp_path / 'web' / 'cnki-archives'


def test_cnki_archives_store_verified_pdfs_and_record_skips(reading, archive_site, tmp_path):
    catalog, provider, bundle, _ = reading
    app, directory = archive_site
    source = tmp_path / 'source.pdf'
    _pdf(source)
    missing = build_bundle(source, provider.root, {**catalog.resource_paper(2), 'paper_id': 2})
    (Path(missing['bundle']) / 'original/paper.pdf').unlink()
    corrupt = build_bundle(source, provider.root, {**catalog.resource_paper(3), 'paper_id': 3})
    corrupt_pdf = Path(corrupt['bundle']) / 'original/paper.pdf'
    corrupt_pdf.write_bytes(source.read_bytes() + b'changed since import')
    original = (bundle / 'original/paper.pdf').read_bytes()
    before = _snapshot(provider.root)
    with TestClient(app) as client:
        result = client.post(ARCHIVES, json={'items': [
            {'number': 'cnki:1', 'filename': '2024_电路_A\u030a.PDF'}, '2', 3, 'cnki:999',
        ]})
        assert result.status_code == 200
        value = result.json()
        assert value['ready'] == value['ready_count'] == 1
        assert value['total_bytes'] == len(original)
        assert value['skipped'] == [{'number': '2', 'code': 'file_missing'},
                                    {'number': '3', 'code': 'file_unavailable'},
                                    {'number': 'cnki:999', 'code': 'not_available'}]
        href = value['download_href']
        assert href == value['archive_url']
        token = href.rsplit('/', 1)[1]
        stored = directory / (token + '.zip')
        assert (directory.stat().st_mode & 0o777, stored.stat().st_mode & 0o777) == (0o700, 0o600)
        assert not list(directory.glob('*.part'))
        downloaded = client.get(href)
        assert downloaded.status_code == 200
        assert downloaded.headers['content-type'] == 'application/zip'
        assert downloaded.headers['cache-control'] == 'private, no-store'
        assert downloaded.headers['content-disposition'] == f'attachment; filename="siftra-cnki-{token[:8]}.zip"'
        with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
            filename = '2024_电路_Å.PDF'
            assert archive.namelist() == [filename, '_download_report.json']
            assert all(member.compress_type == zipfile.ZIP_STORED for member in archive.infolist())
            assert archive.read(filename) == original
            assert json.loads(archive.read('_download_report.json')) == {
                'files': [{'number': 'cnki:1', 'filename': filename, 'bytes': len(original)}],
                'skipped': value['skipped'],
            }
        assert client.head('/api/resources/cnki/papers/3/pdf').status_code == 409
        corrupt_pdf.write_bytes(b'junk' + source.read_bytes())
        manifest_path = corrupt_pdf.parent.parent / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['conversion']['sha256'] = hashlib.sha256(corrupt_pdf.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
        signature_check = client.post(ARCHIVES, json={'paper_ids': ['cnki:3']})
        assert signature_check.json() == {
            'ready': 0, 'ready_count': 0, 'total_bytes': 0, 'download_href': None, 'archive_url': None,
            'skipped': [{'number': 'cnki:3', 'code': 'file_unavailable'}],
        }
        assert list(directory.glob('*.zip')) == [stored]
    after = _snapshot(provider.root)
    changed_by_test = {str(path.relative_to(provider.root)) for path in (corrupt_pdf, manifest_path)}
    assert {name for name in before if before[name] != after[name]} == changed_by_test


@pytest.mark.parametrize(('payload', 'code'), [
    ([], 'invalid_archive_request'),
    ({'items': []}, 'invalid_archive_request'),
    ({'paper_ids': '1'}, 'invalid_archive_request'),
    ({'items': [1], 'extra': True}, 'invalid_archive_request'),
    ({'items': [1], 'paper_ids': [1]}, 'invalid_archive_request'),
    ({'items': [True]}, 'invalid_archive_request'),
    ({'items': ['01']}, 'invalid_archive_request'),
    ({'items': ['cnki:1', 1]}, 'invalid_archive_request'),
    ({'items': [{'number': 1, 'paper_id': 1}]}, 'invalid_archive_request'),
    ({'items': [{'number': 1, 'extra': 9}]}, 'invalid_archive_request'),
    ({'items': list(range(1, 102))}, 'too_many_archive_items'),
    ({'items': [{'number': 1, 'filename': 'Straße.pdf'}, {'number': 2, 'filename': 'STRASSE.pdf'}]},
     'duplicate_archive_filename'),
    ({'items': [1, {'number': 2, 'filename': 'CNKI-1.PDF'}]}, 'duplicate_archive_filename'),
])
def test_cnki_archive_request_validation(archive_site, payload, code):
    app, directory = archive_site
    with TestClient(app) as client:
        result = client.post(ARCHIVES, json=payload)
    assert result.status_code == 422 and result.json() == {'error': code}
    assert not directory.exists()


@pytest.mark.parametrize('filename', [
    None, 123, '.pdf', 'file.txt', '../file.pdf', r'folder\file.pdf', ' file.pdf', 'file.pdf ', '.file.pdf',
    'con.report.pdf', 'LPT9.pdf', 'a..pdf', 'a .pdf', 'a:b.pdf', 'a\x00b.pdf', 'a\u202eb.pdf', 'a\u2066b.pdf',
    '中' * 79 + '.pdf',
])
def test_cnki_archive_rejects_unsafe_filename(archive_site, filename):
    with TestClient(archive_site[0]) as client:
        result = client.post(ARCHIVES, json={'items': [{'paper_id': 1, 'filename': filename}]})
    assert result.status_code == 422 and result.json() == {'error': 'invalid_archive_filename'}


def test_cnki_archive_lifetime_and_peer_and_global_capacity(archive_site):
    app, directory = archive_site
    payload = {'paper_ids': [1]}
    with TestClient(app) as one, TestClient(app, client=('other-peer', 50000)) as two:
        hrefs = [one.post(ARCHIVES, json=payload).json()['archive_url'] for _ in range(8)]
        limited = one.post(ARCHIVES, json=payload)
        assert limited.status_code == 429 and limited.json() == {'error': 'too_many_archives'}
        allowed = two.post(ARCHIVES, json=payload)
        assert allowed.status_code == 200
        first = directory / (hrefs[0].rsplit('/', 1)[1] + '.zip')
        expired = time.time() - 3601
        os.utime(first, (expired, expired))
        assert one.get(ARCHIVES + '/invalid').json() == {'error': 'archive_expired'}
        assert not first.exists()
        assert one.get(hrefs[0]).status_code == 404
        assert one.post(ARCHIVES, json=payload).status_code == 200
        for i in range(55):
            (directory / f'{i:032x}.zip').touch()
        assert two.post(ARCHIVES, json=payload).status_code == 429
        stale = directory / f'{0:032x}.zip'
        os.utime(stale, (expired, expired))
        assert two.post(ARCHIVES, json=payload).status_code == 200
        assert not stale.exists()


def test_cnki_archive_counts_concurrent_preparation_against_capacity(archive_site, monkeypatch):
    app, directory = archive_site
    entered, finish = Event(), Event()
    write = cnki_resources._write_archive

    def delayed_write(*args):
        entered.set()
        assert finish.wait(timeout=5)
        return write(*args)

    monkeypatch.setattr(cnki_resources, '_write_archive', delayed_write)
    monkeypatch.setattr(cnki_resources, 'ARCHIVES_PER_PEER', 1)
    with TestClient(app) as one, TestClient(app) as two, ThreadPoolExecutor(1) as pool:
        first = pool.submit(one.post, ARCHIVES, json={'paper_ids': [1]})
        try:
            assert entered.wait(timeout=5)
            assert two.post(ARCHIVES, json={'paper_ids': [1]}).status_code == 429
        finally:
            finish.set()
        assert first.result(timeout=5).status_code == 200
    assert len(list(directory.glob('*.zip'))) == 1
    assert not list(directory.glob('*.part'))


def test_cnki_archive_rechecks_pdf_bytes_even_if_size_and_mtime_are_preserved(reading, archive_site):
    _, _, bundle, _ = reading
    pdf = bundle / 'original/paper.pdf'
    alias = '/api/resources/cnki/papers/1/pdf'
    with TestClient(archive_site[0]) as client:
        assert client.head(alias).status_code == 200
        before = pdf.stat()
        original = pdf.read_bytes()
        pdf.write_bytes(original[:-1] + b'X')
        os.utime(pdf, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert client.head(alias).status_code == 409
        value = client.post(ARCHIVES, json={'paper_ids': [1]}).json()
        assert value['ready'] == 0
        assert value['skipped'] == [{'number': '1', 'code': 'file_unavailable'}]
        assert not list(archive_site[1].iterdir())


def test_missing_not_configured_pdf_only_and_pinned_old_renderings(cnki_catalog, tmp_path):
    source = tmp_path / 'source.pdf'
    _pdf(source)
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        assert client.get('/api/cnki/papers/1/resources').json()['state'] == 'not_configured'
        assert client.get('/api/cnki/papers/999/resources').status_code == 404
    raw = tmp_path / 'raw'
    cnki_catalog.resources = cnki_resources.LocalBundleProvider(raw)
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        assert client.get('/api/cnki/papers/1/resources').json()['state'] == 'missing'
        assert not raw.exists()
    result = build_bundle(source, raw, {'cnki_id': 'CDFD:1024839201.nh', 'paper_id': 1})
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        state = client.get('/api/cnki/papers/1/resources').json()
        assert state['state'] == 'ready' and not state['reading_ready']
        assert state['resources']['document']['state'] == 'not_configured'
        assert client.get('/api/cnki/papers/1/document').json() == {'state': 'not_configured', 'document': None}
        assert client.get('/api/cnki/papers/1/files/pdf').status_code == 200
        version = result['manifest']['active_render_id']
        assert client.get('/api/cnki/papers/1/body', params={'version': version}).status_code == 404
        assert client.get('/api/cnki/papers?has_fulltext=1').json()['items'][0]['has_document'] is False


@pytest.mark.parametrize('target_file', ['original/paper.pdf', 'derived/body'])
def test_symlink_files_never_escape_the_bundle(reading, tmp_path, target_file):
    catalog, _, target, version = reading
    outside = tmp_path / 'outside'
    outside.write_text('PRIVATE SYNTHETIC CONTENT')
    path = target / ('derived/' + version + '/content.html' if target_file == 'derived/body' else target_file)
    path.unlink()
    path.symlink_to(outside)
    url = '/api/cnki/papers/1/body?version=' + version if target_file == 'derived/body' else '/api/cnki/papers/1/files/pdf'
    with TestClient(Starlette(routes=cnki.routes(catalog))) as client:
        response = client.get(url)
        assert response.status_code in (404, 503)
        assert 'PRIVATE' not in response.text and str(outside) not in response.text


@pytest.mark.parametrize('version', ['../escape', 'a' * 31, 'G' * 32, ''])
def test_version_validation_and_traversal_rejection(reading, version):
    catalog, _, _, _ = reading
    with TestClient(Starlette(routes=cnki.routes(catalog))) as client:
        assert client.get('/api/cnki/papers/1/body', params={'version': version}).status_code == 422
        assert client.get('/api/cnki/papers/1/assets/fig_0001.png', params={'version': version}).status_code == 422


@pytest.mark.parametrize('asset', ['file.svg', 'figure.png.exe', '..%5csecret.png', '%2e%2e%2fmanifest.json', 'unknown.png'])
def test_asset_allowlist_blocks_traversal_svg_and_undeclared_files(reading, asset):
    catalog, _, _, version = reading
    with TestClient(Starlette(routes=cnki.routes(catalog))) as client:
        assert client.get('/api/cnki/papers/1/assets/' + asset, params={'version': version}).status_code == 404


def test_forged_raster_and_bad_pdf_signature_fail(reading):
    catalog, _, target, version = reading
    _rehash(target, version, 'assets/fig_0001.png', b'<svg><script>bad()</script></svg>')
    with TestClient(Starlette(routes=cnki.routes(catalog))) as client:
        assert client.get('/api/cnki/papers/1/assets/fig_0001.png', params={'version': version}).status_code == 503
        (target / 'original/paper.pdf').write_bytes(b'not a PDF')
        assert client.get('/api/cnki/papers/1/files/pdf').status_code == 503
        assert client.get('/api/cnki/papers/1/body', params={'version': version}).status_code == 200


def test_manifest_identity_digest_and_version_are_bound_to_paper(reading):
    catalog, _, target, version = reading
    with TestClient(Starlette(routes=cnki.routes(catalog))) as client:
        assert client.get('/api/cnki/papers/1/body?version=' + 'c' * 32).status_code == 404
        path = target / 'derived' / version / 'content.html'
        path.write_text('tampered')
        assert client.get('/api/cnki/papers/1/body?version=' + version).status_code == 409
        manifest = json.loads((target / 'manifest.json').read_text())
        manifest['cnki_id'] = 'CDFD:different-paper'
        (target / 'manifest.json').write_text(json.dumps(manifest))
        assert client.get('/api/cnki/papers/1/resources').status_code == 409


def test_body_rewrites_assets_and_rejects_active_markup_even_for_a_valid_digest(reading):
    catalog, _, target, version = reading
    source = ('<h1 id="section-1" onclick="bad()">Title</h1><script>bad()</script><svg onload="bad()"/>'
              '<iframe src="https://evil.example"/><p style="background:url(https://evil.example)">Body</p>'
              '<a href="javascript:bad()" data-citation-order="7">[7]</a>'
              '<span class="doc-math" data-copy-tex="x+1">x+1</span>'
              '<img src="https://evil.example/fig_0001.png" data-asset-id="fig_0001.png" onerror="bad()">')
    _rehash(target, version, 'content.html', source.encode())
    with TestClient(Starlette(routes=cnki.routes(catalog))) as client:
        response = client.get('/api/cnki/papers/1/body', params={'version': version})
        assert response.status_code == 200
        assert all(fragment not in response.text for fragment in ('<script', '<svg', '<iframe', 'onclick', 'onerror', 'javascript:', 'evil.example', 'style='))
        assert 'data-copy-tex="x+1"' in response.text
        assert f'/api/cnki/papers/1/assets/fig_0001.png?version={version}' in response.text


def test_old_render_is_available_after_switching_to_pdf_only(reading, tmp_path):
    catalog, _, _target, old = reading
    source = tmp_path / 'p.pdf'
    result = build_bundle(source, catalog.config['raw_root'], {'cnki_id': 'CDFD:1024839201.nh', 'paper_id': 1})
    assert result['manifest']['active_render_id'] != old
    with TestClient(Starlette(routes=cnki.routes(catalog))) as client:
        assert client.get('/api/cnki/papers/1/document').json()['state'] == 'not_configured'
        assert client.get('/api/cnki/papers/1/body', params={'version': old}).status_code == 200
        assert client.get('/api/cnki/papers/1/document', params={'version': old}).json()['state'] == 'ready'


def test_safe_keys_match_builder_and_external_provider_route_ownership(reading):
    catalog, provider, _, _ = reading
    for key in ('ordinary.nh', '../escape', 'd.cnki.synthetic.2024.000001', 'title/unsafe'):
        assert cnki_resources._safe_key(key) == safe_item_key(key)
    catalog.config['resource_backend'] = 'external'
    declared = cnki.routes(catalog)
    assert not any(route.path.endswith('/resources') for route in declared)
    # The same read-only interface may be registered by siftra.web_resources.
    declared += cnki_resources.resource_routes(catalog, provider)
    with TestClient(Starlette(routes=declared)) as client:
        assert client.get('/api/cnki/papers/1/resources').json()['state'] == 'ready'


def test_real_application_mount_and_security_headers(reading, tmp_path, monkeypatch):
    from siftra.config import Config
    from siftra.web.app import create_app
    catalog, _, _, version = reading
    profile = tmp_path / 'reader.json'
    profile.write_text(json.dumps(catalog.config))
    monkeypatch.setenv('SIFTRA_CNKI_READER_CONFIG', str(profile))
    monkeypatch.setenv('SIFTRA_WEB_STATE', str(tmp_path / 'state'))
    with TestClient(create_app(Config(tmp_path, tmp_path / 'runtime', {}), reader_auth="public"), base_url='http://localhost') as client:
        assert client.get('/api/cnki/papers/1/resources').json()['reading_ready']
        body = client.get('/api/cnki/papers/1/body', params={'version': version})
        assert body.status_code == 200 and "frame-ancestors 'self'" in body.headers['content-security-policy']
        assert client.get('/api/cnki/papers/1/files/pdf').content.startswith(b'%PDF-')
        assert client.post('/api/cnki/papers/1/resources').status_code == 405


def test_missing_pdf_does_not_hide_a_ready_document(reading):
    catalog, _, target, version = reading
    (target / 'original/paper.pdf').unlink()
    with TestClient(Starlette(routes=cnki.routes(catalog))) as client:
        state = client.get('/api/cnki/papers/1/resources').json()
        assert state['resources']['pdf']['state'] == 'missing' and state['reading_ready']
        assert client.get('/api/cnki/papers/1/body', params={'version': version}).status_code == 200
        assert client.get('/api/cnki/papers/1/files/pdf').status_code == 404
        assert client.get('/api/cnki/papers?has_fulltext=1').json()['total'] == 1

"""Exercise the two independent FTS indexes through the mounted reader routes."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient
from test_cnki_reader import cnki_catalog as cnki_catalog  # noqa: PLC0414 - pytest fixture re-export
from test_cnki_reader import native_rows
from test_cnki_resources_web import _rehash
from test_cnki_resources_web import reading as reading  # noqa: PLC0414 - pytest fixture re-export
from test_web_fulltext import body_site as body_site  # noqa: PLC0414 - pytest fixture re-export
from test_web_fulltext import providers

from siftra.web import cnki, fulltext
from siftra.web import cnki_fulltext as ft
from siftra.web.app import create_app
from siftra.web.cnki_bundle.builder import build_bundle

BODY = ('<h2 id="design">Bandgap Reference</h2><ul><li><p>设计带隙基准源'
        '<span class="doc-math">x+1</span>与其他电路。</p></li></ul>'
        '<p>Measured Ｂａｎｄｇａｐ reference.</p><figcaption>Bandgap Reference 电流</figcaption>')


@pytest.fixture
def library(reading):
    catalog, _, first, version = reading
    _rehash(first, version, "content.html", BODY.encode())
    second = first.parents[1] / "CMFD" / "1023718402.nh"
    shutil.copytree(first, second)
    manifest = json.loads((second / "manifest.json").read_text())
    manifest.update(cnki_id="CMFD:" + second.name, db_code="CMFD", item_key=second.name, paper_id=None)
    (second / "manifest.json").write_text(json.dumps(manifest))
    _rehash(second, version, "content.html", b"<p>English only Bandgap Reference.</p>")
    return catalog, first, second, version


def test_sync_cli_replacement_and_cleanup(library, tmp_path):
    catalog, first, second, _ = library
    profile = tmp_path / "reader.json"
    profile.write_text(json.dumps(catalog.config))
    path = ft.fulltext_path(catalog.config)
    assert path.name == "cnki-fulltext.sqlite"
    def cli(*args):
        return json.loads(subprocess.check_output(
            [sys.executable, "-m", "siftra.web.cnki_fulltext", "--config", str(profile), "sync", *args],
            env={**os.environ, "PYTHONPATH": str(Path(ft.__file__).resolve().parents[2])}))
    assert cli() == {'status': "complete", 'indexed': 2, 'unchanged': 0, 'removed': 0, 'documents': 2, 'passages': 5, 'path': str(path)}
    assert ft.sync(profile)["unchanged"] == 2
    assert cli("--force")["indexed"] == 2
    (second / "derived" / "v2").mkdir()
    (second / "derived" / "v2" / "content.html").write_text("<p>replacement</p>")
    m = json.loads((second / "manifest.json").read_text())
    m["active_render_id"] = "v2"
    (second / "manifest.json").write_text(json.dumps(m))
    assert ft.sync(profile)["indexed"] == 1
    assert ft.paper_passages(catalog.config, 2, q="bandgap reference")["total"] == 0
    assert ft.paper_passages(catalog.config, 2, q="replacement")["version"] == "v2"
    with sqlite3.connect(catalog.config["index_path"]) as db:
        db.execute("UPDATE documents SET deleted=1 WHERE id=2")
    assert ft.sync(profile)["removed"] == 1
    m = json.loads((first / "manifest.json").read_text())
    m.update(reading_state="failed", resources={})
    version = m["active_render_id"]
    (first / "derived" / version / "pdf_pages.json").unlink()
    (first / "manifest.json").write_text(json.dumps(m))
    result = ft.sync(profile)
    assert (result["removed"], result["documents"], result["passages"]) == (1, 0, 0)
    assert ft.status(catalog.config)["synced_at"]
    assert not (path.parent / "fulltext.sqlite").exists()


def test_builder_hook_and_manifest_only_sync(reading, tmp_path):
    catalog, _, target, version = reading
    path = tmp_path / "configured.sqlite"
    result = build_bundle(tmp_path / "p.pdf", catalog.config["raw_root"], {"cnki_id": "CDFD:" + target.name, "paper_id": 1},
                          mineru_output=tmp_path / "mineru", fulltext_sqlite_path=path)
    cfg = {"raw_root": catalog.config["raw_root"], "fulltext_sqlite_path": str(path)}
    assert result["manifest"]["active_render_id"] == version
    assert ft.paper_passages(cfg, 1, q="formula")["total"] == 1
    assert ft.sync(cfg)["unchanged"] == 1
    (target / "derived" / version / "content.html").unlink()
    assert ft.sync(cfg)["removed"] == 1
    assert ft.fulltext_path({"raw_root": str(tmp_path)}) == tmp_path / "cnki-fulltext.sqlite"


def test_passage_identity_after_catalog_id_reuse(library):
    catalog, _, _, version = library
    ft.sync(catalog.config)
    with sqlite3.connect(catalog.config["index_path"]) as db:
        db.execute("UPDATE documents SET cnki_id='CDFD:replacement.nh' WHERE id=1")
    assert ft.paper_passages(catalog.config, 1, q="带隙基准")["version"] == version
    for query in ("带隙基准", ""):
        result = catalog.passages(1, q=query, limit=1)
        assert result["state"] == "not_indexed" and result["version"] is None
        assert result["items"] == [] and result["total"] == 0 and result["next_offset"] is None


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError, RuntimeError])
def test_sync_missing_or_unreadable_papers(library, monkeypatch, error):
    catalog, first, second, version = library
    config = catalog.config
    ft.sync(config)
    before = ft.status(config)
    hits = catalog.passages(1, q="带隙基准")
    assert hits["total"] == 4
    monkeypatch.setattr(ft, "now", lambda: "unexpected update")
    if error in (FileNotFoundError, RuntimeError):
        first.parents[1].rename(first.parents[1].with_name("offline"))
        if error is RuntimeError:
            first.parents[1].mkdir()
    else:
        _rehash(first, version, "content.html", b"<p>replacement</p>")
        scandir = os.scandir

        def denied(path):
            if path == second.parent:
                raise PermissionError(path)
            return scandir(path)

        monkeypatch.setattr(os, "scandir", denied)
    with pytest.raises(error):
        ft.sync(config, force=True)
    assert ft.status(config) == before
    assert catalog.passages(1, q="带隙基准") == hits


def test_search_filter_order_and_parity(library):
    catalog, _, _, version = library
    ft.sync(catalog.config)
    paths = [Path(catalog.config["index_path"]), ft.fulltext_path(catalog.config)]
    before = [p.read_bytes() for p in paths]
    with TestClient(Starlette(routes=cnki.routes(catalog))) as client:
        def search(**options):
            response = client.get("/api/cnki/papers", params={"field": "body", "q": "带隙基准", **options})
            assert response.status_code == 200, response.text
            return response.json()
        result = search(limit=1)
        first = result["items"][0]
        assert result["scope"] == "fulltext" and result["total"] == 2
        assert first["number"] == "1" and first["match_count"] == first["passage_total"] == 4
        assert [r["ordinal"] for r in first["passages"]] == [1, 2, 3]
        assert search(cursor=result["next_cursor"])["items"][0]["number"] == "2"
        assert search(view="top")["items"][0]["position"] == 1
        assert search(view="top")["next_cursor"] is None
        assert search(terms="exact")["items"][0]["match_count"] == 1
        assert search(totals="only")["items"] == [] and search(totals="defer")["total"] is None
        options = {'degree': "doctoral", 'institution': "交通", 'major': "微电子", 'advisor': "王立新", 'clc': "TN432",
                       'year_from': 2024, 'year_to': 2024, 'has_fulltext': "1"}
        assert search(**options)["total"] == 1
        taxonomy = {"inst_tiers": "cas_ic,me_9", "inst_any": "上海交大,复旦大学", "ic_tracks": "rf_mmwave,analog_power"}
        filtered = search(**taxonomy)
        assert filtered["total"] == 1
        assert filtered["items"][0]["ic_tracks"][0] == {"key": "rf_mmwave", "is_primary": True}
        assert search(**{**taxonomy, "ic_tracks": "memory"})["total"] == 0
        for key, value in {'degree': "master", 'institution': "清华", 'major': "unmatched", 'advisor': "王", 'clc': "ZZ",
                               'year_from': 2025, 'year_to': 2023, 'has_fulltext': "0"}.items():
            filters = dict(options)
            if key == "year_from":
                filters.pop("year_to")
            if key == "year_to":
                filters.pop("year_from")
            assert search(**{**filters, key: value})["total"] == 0
        url = "/api/cnki/papers/1/passages"
        page = client.get(url, params={"q": "带隙基准", "limit": 2}).json()
        assert page["next_offset"] == 2 and page["state"] == "indexed"
        all_hits = page["items"] + client.get(url, params={"q": "带隙基准", "offset": 2}).json()["items"]
        assert page["total"] == len(all_hits) == 4
        assert {"带隙基准", "带 隙 基 准", "bandgap reference"} <= set(page["query"]["alternatives"][0])
        for hit, leaf in zip(all_hits, fulltext.passages(BODY)):
            assert {k: hit[k] for k in leaf} == leaf
            assert hit["version"] == version and hit["fingerprint"] == fulltext.fingerprint(leaf["text"])
            assert hit["excerpt"] == {"text": hit["snippet"], "highlights": hit["highlights"]}
        assert "⋯" in all_hits[1]["text"] and all_hits[1]["section_id"] == "design"
        assert all_hits[1]["highlights"] == [[2, 7]]
        assert all_hits[2]["highlights"] == [[9, 26]]
        for bad in ({"offset": -1}, {"limit": 201}, {"q": "a"*601}, {"terms": "bad"}):
            assert client.get(url, params=bad).status_code == 422
        assert client.get("/api/cnki/papers/999/passages").status_code == 404
    assert [p.read_bytes() for p in paths] == before
    assert not list(paths[1].parent.glob(paths[1].name + "-*"))


def test_missing_index_validation(cnki_catalog):
    config = cnki_catalog.config
    assert ft.status(config) == {'enabled': False, 'phase': "missing", 'documents': 0, 'passages': 0, 'synced_at': None}
    assert ft.paper_passages(config, 1, q="ADC")["state"] == "disabled"
    for q in ("", "a"*600):
        assert cnki_catalog.search(q, field="body")["items"] == []
        with pytest.raises(ValueError, match="invalid_cursor"):
            cnki_catalog.search(q, field="body", cursor="invalid")
    for q in ("a"*601, "!!!"):
        with pytest.raises(ValueError, match="invalid_query"):
            cnki_catalog.search(q, field="body")
    assert not ft.fulltext_path(config).exists()


@pytest.mark.parametrize("concept", cnki.CONCEPTS, ids=lambda c: c["id"])
def test_all_bilingual_concepts(concept, tmp_path):
    path = tmp_path / "cnki-fulltext.sqlite"
    with sqlite3.connect(path) as db:
        ft.initialize(db)
        ft.index_paper(db, paper_id=1, cnki_id="CNKI:forms", render_version="v1",
                       html="".join(f"<p>{form}</p>" for form in concept["forms"]))
    forms = concept["forms"]
    for form in forms:
        hits = ft.paper_passages({"fulltext_sqlite_path": path}, 1, q=form)
        assert [h["text"] for h in hits["items"]] == forms
        assert all(h["highlights"] for h in hits["items"])


def test_real_mixed_unified_body_http(library, body_site, tmp_path, monkeypatch):
    catalog, _, _, _ = library
    cfg, provider = body_site
    provider.documents["203"] = ("v1", "<p>A bandgap reference for a sensor.</p>")
    fulltext.run_fulltext_index(cfg, once=True, providers=providers(provider))
    ft.sync(catalog.config)
    profile = tmp_path / "unified.json"
    profile.write_text(json.dumps(catalog.config))
    monkeypatch.setenv("SIFTRA_CNKI_READER_CONFIG", str(profile))
    paths = [Path(catalog.config["index_path"]), ft.fulltext_path(catalog.config),
             fulltext.path(), fulltext.path().with_name("search.sqlite")]
    with TestClient(create_app(cfg, reader_auth="public")) as client:
        before = [p.read_bytes() for p in paths]
        url = "/api/search/unified"
        args = {'field': "body", 'q': "带隙基准"}
        sole = client.get(url, params={**args, "sources": "cnki"}).json()
        assert sole["fulltext"]["documents"] == sole["total"] == 2
        def mixed(**opts):
            return client.get(url, params={**args, "sources": "ieee,cnki", **opts}).json()
        both = mixed()
        assert both["total"] == 3 and both["fulltext"]["documents"] == 5
        assert [(p["source"], p["rrf_rank"]) for p in both["items"]] == [("cnki", 1), ("ieee", 1), ("cnki", 2)]
        assert mixed(terms="exact")["sources"]["ieee"]["total"] == 0
        assert [p.read_bytes() for p in paths] == before


def test_body_native_filters_and_metric_sort(library):
    catalog, *_ = library
    native_rows(catalog)
    ft.sync(catalog.config)
    def search(**options):
        return catalog.search("带隙基准", field="body", **options)
    assert [row["paper_id"] for row in search(sort="downloads")["items"]] == ["2", "1"]
    assert [row["paper_id"] for row in search(sort="cited")["items"]] == ["1", "2"]
    options = dict(sort="downloads", cnki_flag="highly_cited,excellent", fund_filter="nsfc",
                   special_topic="射频", inst_tiers="me_9", inst_any="上海交大", ic_tracks="rf_mmwave")
    result = search(**options)
    assert result["total"] == 1 and result["items"][0]["paper_id"] == "1"
    assert result["items"][0]["ic_tracks"][0] == {"key": "rf_mmwave", "is_primary": True}
    assert search(**{**options, "ic_tracks": "memory"})["total"] == 0


def test_pdf_only_bundle_index_agent_pagination_and_legacy_fallback(reading, tmp_path, monkeypatch):
    import hashlib
    import pymupdf as fitz

    from siftra.web import cnki_agent
    from siftra.web.cnki_bundle import builder

    catalog, _, target, html_version = reading
    source = tmp_path / 'p.pdf'
    db_path = ft.fulltext_path(catalog.config)
    html_render = (target / 'derived' / html_version / 'content.html').read_bytes()
    monkeypatch.setattr(builder, 'fetch_output', lambda *_: pytest.fail('PDF-only build called MinerU'))
    identity = {'cnki_id': 'CDFD:' + target.name, 'paper_id': 1}
    result = build_bundle(source, catalog.config['raw_root'], identity, fulltext_sqlite_path=db_path)
    manifest = result['manifest']
    version = manifest['active_render_id']
    derived = target / 'derived' / version
    data = (derived / 'pdf_pages.json').read_bytes()
    pages = json.loads(data)['pages']
    assert manifest['reading_state'] == 'not_configured'
    assert hashlib.sha256(data).hexdigest() == manifest['renders'][version]['pdf_pages.json']
    assert [entry['section'] for entry in pages] == [None, 'Introduction', 'Introduction']
    assert (derived / 'enrich_patch.json').is_file()
    assert (target / 'derived' / html_version / 'content.html').read_bytes() == html_render
    assert ft.sync(catalog.config)['unchanged'] == 1

    content = '/api/cnki/papers/1/content'
    with TestClient(Starlette(routes=cnki.routes(catalog) + cnki_agent.routes(catalog))) as client:
        hit = client.get('/api/cnki/papers', params={'field': 'body', 'q': 'Synthetic PDF'}).json()['items'][0]
        assert hit['resources']['reading_ready'] is False
        assert [(p['kind'], p['section_id'], p['version']) for p in hit['passages']] == [
            ('pdf_page', 'page=1', version), ('pdf_page', 'page=2', version), ('pdf_page', 'page=3', version),
        ]
        old = client.get(content, params={'version': html_version}).json()
        assert old['version'] == html_version and 'formula' in old['content']
        test_pages = {'schema_version': 1, 'pages': [
            {'page': 2, 'section': 'Introduction <heading>',
             'text': ('vector test <script> & ' * 80).strip()},
            {'page': 3, 'section': None, 'text': 'Final thesis page.'},
        ]}
        _rehash(target, version, 'pdf_pages.json', json.dumps(test_pages).encode())
        first = client.get(content, params={'limit': 1000, 'format': 'html'}).json()
        assert first['document_source'] == 'cnki_pdf_text' and first['next_cursor']
        assert first['citation'] == {'paper_id': '1', 'cnki_id': identity['cnki_id'],
                                     'paper_url': '/cnki/papers/1', 'version': version}
        later = client.get(content, params={'cursor': first['next_cursor'], 'format': 'html'}).json()
        assert later['version'] == version and later['offset'] > first['offset']
        assert {block['section_id'] for block in first['blocks'] + later['blocks']} == {'page-2', 'page-3'}
        rendered = first['content'] + later['content']
        assert '<script>' not in rendered and '&lt;script&gt;' in rendered

        # A changed artifact fails its digest check before the PDF fallback.
        (derived / 'pdf_pages.json').write_text('{}')
        assert client.get(content).status_code == 409
        (derived / 'pdf_pages.json').unlink()
        on_disk = json.loads((target / 'manifest.json').read_text())
        del on_disk['renders'][version]['pdf_pages.json']
        (target / 'manifest.json').write_text(json.dumps(on_disk))
        before = {p: p.read_bytes() for p in derived.iterdir() if p.is_file()}
        legacy = client.get(content).json()
        assert legacy['document_source'] == 'cnki_pdf_text' and 'Synthetic PDF' in legacy['content']
        assert {p: p.read_bytes() for p in derived.iterdir() if p.is_file()} == before

    scan = tmp_path / 'scan.pdf'
    with fitz.open() as pdf:
        pdf.new_page().draw_rect(fitz.Rect(20, 20, 80, 80), fill=(0, 0, 0))
        pdf.save(scan)
    scan_bundle = build_bundle(scan, catalog.config['raw_root'], {'cnki_id': 'CMFD:1023718402.nh', 'paper_id': 2},
                               fulltext_sqlite_path=db_path)
    scan_version = scan_bundle['manifest']['active_render_id']
    scan_pages = Path(scan_bundle['bundle']) / 'derived' / scan_version / 'pdf_pages.json'
    assert json.loads(scan_pages.read_text()) == {'schema_version': 1, 'pages': []}
    assert ft.paper_passages(catalog.config, 2, q='thesis')['state'] == 'not_indexed'
    with TestClient(Starlette(routes=cnki_agent.routes(catalog))) as client:
        response = client.get('/api/cnki/papers/2/content')
        assert response.status_code == 409 and response.json()['error'] == 'content_not_ready'


def test_pdf_cleaning_preserves_physical_pages_and_native_overlay():
    from siftra.web.cnki_bundle.extractor import extract_clean_pdf_pages

    raw = ['某大学博士学位论文\n 1\n\nText one.\n—— 1 ——', 'Broken \ue004 page', ' \n',
           'Another page\nFirst\nSecond\n123\nThird\nFourth\nFifth\n VI']
    native = [{'page': 2, 'source': 'native_glyphs', 'text_state': 'complete', 'text': 'Native body.\n2'},
              {'page': 3, 'source': 'native_glyphs', 'text_state': 'partial', 'text': 'Incomplete'},
              {'page': 4, 'source': 'native_glyphs', 'text_state': 'complete', 'text': 'Bad \ue000 glyph'}]
    toc = [{'page': 2, 'title': 'Chapter'}, {'page': 2, 'title': 'Section'}]
    result = extract_clean_pdf_pages(raw, toc=toc, native_pages=native, source_format='HN-B')
    assert [(p['page'], p['section']) for p in result['pages']] == [(1, None), (2, 'Section'), (4, 'Section')]
    assert result['pages'][0]['text'] == 'Text one.'
    assert result['pages'][1]['text'] == 'Native body.'
    assert '\n123\n' in result['pages'][2]['text'] and not result['pages'][2]['text'].endswith('VI')
    hna = extract_clean_pdf_pages(raw, toc=toc, native_pages=native, source_format='HN-A')
    assert [p['page'] for p in hna['pages']] == [1, 4]
    rows = ft.extract_pdf_page_passages({'pages': [{'page': 5, 'text': 'One paragraph.\n\nSecond paragraph.'}]})
    assert [(r['ordinal'], r['section'], r['section_id'], r['text']) for r in rows] == [
        (0, '第 5 页', 'page=5', 'One paragraph.'), (1, '第 5 页', 'page=5', 'Second paragraph.'),
    ]


def test_search_body_totals_only_skips_hits_and_deduplicates_per_paper(library, monkeypatch):
    catalog, *_ = library
    ft.sync(catalog.config)
    monkeypatch.setattr(ft, "_hit", lambda *args, **kwargs: pytest.fail("totals=only must not build hit snippets"))
    locate_calls = 0
    real_locate = ft.locate_passage_ranges

    def spy_locate(text, groups):
        nonlocal locate_calls
        locate_calls += 1
        return real_locate(text, groups)

    monkeypatch.setattr(ft, "locate_passage_ranges", spy_locate)
    res = catalog.search("带隙基准", field="body", totals="only")
    assert res["total"] == 2 and res["items"] == [] and res["next_cursor"] is None
    # Paper 1 has 4 matching passages and paper 2 has 1; totals=only verifies at most 1 matching passage per paper.
    assert locate_calls == 2

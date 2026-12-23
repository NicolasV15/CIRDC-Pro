import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest
import pymysql
from starlette.applications import Starlette
from starlette.testclient import TestClient

from siftra.web.cnki import Catalog, _tokenize, resolve, routes
from siftra.web.cnki_taxonomy import VALID_INST_TIERS, VALID_IC_TRACKS, classify_institution, classify_ic_tracks


def _index_text(text):
    return " ".join(_tokenize(text))


def _contract_module(name):
    root = Path(__file__).resolve().parents[2]
    path = root / "src" / "siftra" / "cnki" / (name + ".py")
    if not path.is_file():
        path = root / "src" / "cirdc" / "cnki" / (name + ".py")
    spec = importlib.util.spec_from_file_location("contract_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cnki_identifier_resolution():
    assert resolve("https://kns.cnki.net/kcms2/article/abstract?dbcode=CDFD&filename=1024839201.nh") == (
        "CDFD:1024839201.nh",
        "1024839201.nh",
    )
    assert resolve("CMFD:1023718402.nh") == ("CMFD:1023718402.nh", "1023718402.nh")
    assert resolve("https://link.cnki.net/doi/10.27154/d.cnki.ghnsu.2026.000131") == (
        None,
        "d.cnki.ghnsu.2026.000131",
    )
    assert resolve("10.27154/d.cnki.ghnsu.2026.000131") == (None, "d.cnki.ghnsu.2026.000131")
    with pytest.raises(ValueError):
        resolve("https://evil.example/kcms2?dbcode=CDFD&filename=1024.nh")
    with pytest.raises(ValueError):
        resolve("../1024.nh")


@pytest.fixture
def cnki_catalog(tmp_path):
    index_file = tmp_path / "cnki-index.sqlite"
    docs = [
        {
            "cnki_id": "CDFD:1024839201.nh",
            "db_code": "CDFD",
            "filename": "1024839201.nh",
            "degree": "doctoral",
            "title": "基于28nm CMOS工艺的毫米波低噪声放大器研究",
            "title_en": "Millimeter-Wave Low-Noise Amplifier in 28nm CMOS",
            "author": "张明远",
            "advisors": ["王立新"],
            "institution": "上海交通大学",
            "major": "微电子学与固体电子学",
            "degree_year": 2024,
            "clc_codes": ["TN432", "TN722.3"],
            "keywords": ["低噪声放大器", "毫米波", "CMOS"],
            "keywords_en": ["LNA", "CMOS"],
            "abstract": "针对毫米波前端，设计宽带低噪声放大器。",
            "abstract_en": "A wideband millimeter-wave LNA in 28nm CMOS.",
            "doi": None,
            "cnki_url": "https://kns.cnki.net/kcms2/article/abstract?dbcode=CDFD&filename=1024839201.nh",
        },
        {
            "cnki_id": "CMFD:1023718402.nh",
            "db_code": "CMFD",
            "filename": "1023718402.nh",
            "degree": "master",
            "title": "高精度逐次逼近型模数转换器关键技术研究",
            "title_en": None,
            "author": "李思涵",
            "advisors": ["陈志强"],
            "institution": "清华大学",
            "major": "集成电路科学与工程",
            "degree_year": 2023,
            "clc_codes": ["TN792"],
            "keywords": ["逐次逼近型模数转换器", "低功耗"],
            "keywords_en": [],
            "abstract": "提出一种低功耗高精度SAR ADC与校准方法。",
            "abstract_en": None,
            "doi": None,
            "cnki_url": "https://kns.cnki.net/kcms2/article/abstract?dbcode=CMFD&filename=1023718402.nh",
        },
        {
            "cnki_id": "CDFD:1025910003.nh",
            "db_code": "CDFD",
            "filename": "1025910003.nh",
            "degree": "doctoral",
            "title": "低温CMOS量子比特控制电路中的低抖动锁相环设计",
            "title_en": "Low-Jitter PLL Design in Cryo-CMOS Qubit Control Circuits",
            "author": "赵宇航",
            "advisors": ["刘建国"],
            "institution": "复旦大学",
            "major": "集成电路工程",
            "degree_year": 2025,
            "clc_codes": ["TN432"],
            "keywords": ["低温CMOS", "锁相环"],
            "keywords_en": ["Cryo-CMOS", "PLL"],
            "abstract": "研究4K低温环境下的低相位噪声锁相环芯片。",
            "abstract_en": None,
            "doi": None,
            "cnki_url": "https://kns.cnki.net/kcms2/article/abstract?dbcode=CDFD&filename=1025910003.nh",
        },
    ]
    with sqlite3.connect(index_file) as db:
        db.execute("CREATE TABLE identity(singleton INTEGER PRIMARY KEY, database_id TEXT NOT NULL, schema_version INTEGER NOT NULL DEFAULT 1)")
        db.execute("INSERT INTO identity VALUES (1, 'cnki-fixture', 1)")
        db.execute(
            """CREATE TABLE documents(
                id INTEGER PRIMARY KEY, cnki_id TEXT UNIQUE, db_code TEXT, filename TEXT, degree TEXT,
                title TEXT, title_en TEXT, author TEXT, advisors TEXT, institution TEXT, major TEXT,
                degree_year INTEGER, clc_codes TEXT, keywords TEXT, abstract TEXT, abstract_en TEXT,
                doi TEXT, cnki_url TEXT, document TEXT, content_hash TEXT, deleted INTEGER DEFAULT 0
            )"""
        )
        db.execute(
            "CREATE VIRTUAL TABLE metadata_fts USING fts5(title, author, advisor, institution, major, keywords, abstract, clc, tokenize='unicode61 remove_diacritics 2')"
        )
        contract = _contract_module("schema")
        # Exercise the read-only compatibility path before writer-side projection.
        for statement in contract.SQLITE_DDL.split(";"):
            if statement.strip() and not statement.lstrip().startswith("CREATE INDEX IF NOT EXISTS docs_"):
                db.execute(statement)
        db.execute("ALTER TABLE documents ADD COLUMN unit_code TEXT")
        for i, doc in enumerate(docs, 1):
            tiers = classify_institution(doc['institution'], doc.get('unit_code'))
            db.executemany("INSERT INTO paper_institution_tiers VALUES(?,?,?)",
                           ((i, tiers["inst_key"], tier) for tier in tiers["tiers"]))
            db.executemany("INSERT INTO paper_ic_tracks VALUES(?,?,?,?)",
                           ((i, track["key"], track["is_primary"], track["score"]) for track in classify_ic_tracks(doc)))
            advisors = "; ".join(doc["advisors"])
            clc = "; ".join(doc["clc_codes"])
            kw = "; ".join(doc["keywords"] + doc["keywords_en"])
            db.execute(
                "INSERT INTO documents(id,cnki_id,db_code,filename,degree,title,title_en,author,advisors,institution,major,degree_year,clc_codes,keywords,abstract,abstract_en,doi,cnki_url,document,content_hash,deleted) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (
                    i, doc["cnki_id"], doc["db_code"], doc["filename"], doc["degree"],
                    doc["title"], doc["title_en"], doc["author"], advisors, doc["institution"],
                    doc["major"], doc["degree_year"], clc, kw, doc["abstract"], doc["abstract_en"],
                    doc["doi"], doc["cnki_url"], json.dumps(doc, ensure_ascii=False), "hash",
                ),
            )
            db.executemany("INSERT INTO paper_advisors(paper_id,advisor_name,advisor_order,institution,unit_code,major,degree,degree_year) VALUES (?,?,?,?,?,?,?,?)",
                           [(i, name, order, doc['institution'], 'synthetic-unit', doc['major'], doc['degree'], doc['degree_year'])
                            for order, name in enumerate(doc['advisors'], 1)])
            db.execute("UPDATE documents SET unit_code=? WHERE id=?", ('synthetic-unit', i))
            db.execute("INSERT INTO paper_aliases(alias_kind,alias_value,paper_id) VALUES ('kns_filename',?,?)", (doc['filename'], i))
            db.execute(
                "INSERT INTO metadata_fts(rowid,title,author,advisor,institution,major,keywords,abstract,clc) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    i,
                    _index_text(doc["title"] + " " + (doc["title_en"] or "")),
                    _index_text(doc["author"]),
                    _index_text(advisors),
                    _index_text(doc["institution"]),
                    _index_text(doc["major"]),
                    _index_text(kw),
                    _index_text(doc["abstract"] + " " + (doc["abstract_en"] or "")),
                    _index_text(clc),
                ),
            )
    profile = tmp_path / "cnki-reader.json"
    profile.write_text(
        json.dumps({"mode": "local_preview", "database_id": "cnki-fixture", "index_path": str(index_file)}),
        encoding="utf-8",
    )
    return Catalog(profile)


def test_cnki_search_filters_bilingual_and_routes(cnki_catalog):
    overview = cnki_catalog.overview()
    assert overview["indexed"] == 3
    assert overview["doctoral"] == 2
    assert overview["master"] == 1

    # 2-char Chinese search + bilingual concept expansion
    assert cnki_catalog.search("锁相")["total"] == 1
    assert cnki_catalog.search("LNA")["total"] == 1
    assert cnki_catalog.search("SAR ADC")["total"] == 1
    assert cnki_catalog.search("王立新", field="advisor")["total"] == 1
    assert cnki_catalog.search("", degree="doctoral")["total"] == 2
    assert cnki_catalog.search("", institution="上海交通")["total"] == 1
    assert cnki_catalog.search("", clc="TN432")["total"] == 2
    assert [x["year"] for x in cnki_catalog.search("", sort="year")["items"]] == [2025, 2024, 2023]
    assert cnki_catalog.search("CDFD:1024839201.nh")["total"] == 1

    # Cursor bound to query parameters
    page1 = cnki_catalog.search("", limit=1)
    assert page1["next_cursor"]
    with pytest.raises(ValueError):
        cnki_catalog.search("", limit=1, cursor=page1["next_cursor"], degree="master")

    with TestClient(Starlette(routes=routes(cnki_catalog))) as client:
        assert client.get("/api/cnki/overview").json()["indexed"] == 3
        assert client.get("/api/cnki/papers?q=%E4%BD%8E%E5%99%AA%E5%A3%B0").json()["total"] == 1
        detail = client.get("/api/cnki/papers/1").json()["paper"]
        assert detail["institution"] == "上海交通大学"
        assert detail["advisors"] == ["王立新"]
        assert client.get("/api/cnki/resolve?id=CDFD:1024839201.nh").status_code == 200
        assert client.post("/api/cnki/papers/1").status_code == 405


def test_advisor_aggregation_filters_and_readonly_index(cnki_catalog):
    before = Path(cnki_catalog.config['index_path']).read_bytes()
    assert cnki_catalog.search('', advisor='王立新')['total'] == 1
    assert cnki_catalog.search('', advisor='王')['total'] == 0
    assert cnki_catalog.search('', has_fulltext='1')['total'] == 0
    result = cnki_catalog.advisors(institution='上海交通大学', q='王', degree='doctoral')
    assert result['items'][0]['advisor'] == '王立新'
    assert result['items'][0]['top_majors'] == [{'name': '微电子学与固体电子学', 'count': 1}]
    assert result['items'][0]['top_keywords'][0]['count'] == 1
    assert cnki_catalog.overview()['institutions'][0]['unit_code'] == 'synthetic-unit'
    with cnki_catalog.index_connection() as db, pytest.raises(sqlite3.OperationalError):
        db.execute("UPDATE documents SET title='must never write'")
    assert Path(cnki_catalog.config['index_path']).read_bytes() == before


def test_query_helpers_match_canonical_cjk_contract():
    from siftra.web import cnki
    canonical = _contract_module('cjk')
    queries = ['', '锁相', 'SAR ADC', '28nm CMOS', '“低噪声 放大器”', 'ΣΔ ΔΣ', 'ＡＤＣ', '量子比特;Op amp', '不存在的短词']
    queries += [form for concept in canonical.CONCEPTS for form in concept['forms']]
    for query in queries:
        assert cnki._tokenize(query) == canonical.tokenize(query)
        for terms in ('expand', 'exact'):
            groups = canonical.parse_query(query, terms)
            assert cnki._parse_query(query, terms) == groups
            assert cnki._describe(groups) == canonical.describe(groups)
            if groups:
                assert cnki._fts_expression(groups) == canonical.fts_expression(groups)


def _references_fixture(catalog):
    version, older = 'a' * 32, 'b' * 32
    with sqlite3.connect(catalog.config['index_path']) as db:
        db.execute("INSERT INTO paper_aliases(alias_kind,alias_value,paper_id) VALUES ('doi_slug','d.cnki.synthetic.2024.000001',1)")
        db.execute("INSERT INTO paper_aliases(alias_kind,alias_value,paper_id) VALUES ('cnki_id','CDFD:d.cnki.synthetic.2024.000001',1)")
        db.execute("INSERT INTO cnki_reference_state(paper_id,state,version,total,expected_total,source_presence,checked_at) VALUES (1,'failed',?,4,4,'present','2026-01-01')", (version,))
        for value, state, total in ((version, 'complete', 4), (older, 'partial', 1)):
            db.execute("INSERT INTO cnki_reference_snapshots VALUES (1,?,'fulltext_extract',?,?,?,'2026-01-01',?,?)",
                       (value, state, total, total, '0' * 64, 'private-snapshot.json'))
        for order, kind, number in ((1, 'ieee_paper', '123456'), (2, 'arxiv_paper', '23'), (3, 'cnki_paper', '3'), (4, 'scholar', None)):
            item = {'order': order, 'label': f'[{order}]', 'text': 'Synthetic citation', 'title': 'Synthetic title', 'doi': None,
                    'target_kind': kind, 'target_id': number, 'target_number': number, 'target_url': 'javascript:untrusted'}
            db.execute("INSERT INTO cnki_references(paper_id,version,ordinal,target_kind,data) VALUES (1,?,?,?,?)",
                       (version, order, kind, json.dumps(item)))
            if order == 1:
                db.execute("INSERT INTO cnki_references(paper_id,version,ordinal,target_kind,data) VALUES (1,?,?,?,?)",
                           (older, order, kind, json.dumps(item)))
    return version, older


def test_aliases_references_pages_individual_and_immutable_versions(cnki_catalog):
    version, older = _references_fixture(cnki_catalog)
    before = Path(cnki_catalog.config['index_path']).read_bytes()
    with TestClient(Starlette(routes=routes(cnki_catalog))) as client:
        for value in ('d.cnki.synthetic.2024.000001', 'CDFD:d.cnki.synthetic.2024.000001', '10.1234/d.cnki.synthetic.2024.000001', '1024839201.nh'):
            assert client.get('/api/cnki/resolve', params={'id': value}).json()['paper']['paper_id'] == '1'
        assert client.get('/api/cnki/papers', params={'q': 'd.cnki.synthetic.2024.000001'}).json()['total'] == 1
        first = client.get('/api/cnki/papers/1/references', params={'limit': 2}).json()
        assert first['number'] == '1' and first['state'] == 'failed' and first['next_offset'] == 2
        assert first['items'][0]['target_url'] == '/papers/123456'
        assert first['items'][1]['target_url'] == '/arxiv/papers/23'
        second = client.get('/api/cnki/papers/1/references', params={'offset': 2, 'limit': 2}).json()
        assert second['items'][0]['target_url'] == '/cnki/papers/3'
        assert second['items'][1]['target_url'].startswith('https://scholar.google.com/scholar?')
        assert second['next_offset'] is None
        single = client.get('/api/cnki/papers/1/references/3', params={'version': version}).json()
        assert set(single) == {'number', 'version', 'item'} and single['item']['order'] == 3
        old = client.get('/api/cnki/papers/1/references', params={'version': older}).json()
        assert old['state'] == 'partial' and old['total'] == 1
        assert client.get('/api/cnki/papers/2/references').json()['state'] == 'missing'
        assert client.get('/api/cnki/papers/999/references').status_code == 404
        assert client.get('/api/cnki/papers/1/references/99').status_code == 404
        assert client.get('/api/cnki/papers/1/references?version=' + 'c' * 32).status_code == 404
        for suffix in ('?limit=101', '?offset=-1', '?version=bad'):
            assert client.get('/api/cnki/papers/1/references' + suffix).status_code == 422
        assert client.get('/api/cnki/advisors?q=王').json()['items'][0]['advisor'] == '王立新'
        cursor = client.get('/api/cnki/papers?limit=1').json()['next_cursor']
        assert client.get('/api/cnki/papers', params={'limit': 1, 'cursor': cursor, 'advisor': '王立新'}).status_code == 422
    assert Path(cnki_catalog.config['index_path']).read_bytes() == before


class _MySQLCursor:
    def __init__(self, db):
        self.db, self.rows = db, []
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def execute(self, sql, args=()):
        self.db.log.append((sql, args))
        if sql == 'SET SESSION MAX_EXECUTION_TIME=8000' and getattr(self.db, 'mariadb_mode', False):
            raise pymysql.err.OperationalError(1193, "Unknown system variable 'MAX_EXECUTION_TIME'")
        if sql in ('SET SESSION MAX_EXECUTION_TIME=8000', 'SET SESSION max_statement_time=8', 'SET TRANSACTION READ ONLY'):
            return
        assert sql.startswith('SELECT '), 'Read-only adapter attempted a mutation'
        assert any(q == 'SET TRANSACTION READ ONLY' for q, _ in self.db.log)
        if 'FROM cnki_identity' in sql:
            self.rows = [{'application': 'cirdc-cnki', 'instance_id': self.db.identity, 'schema_version': 1}]
        else:
            sql = sql.replace('%s', '?').replace('FROM papers ', 'FROM documents ').replace('JOIN papers ', 'JOIN documents ')
            self.rows = [dict(r) for r in self.db.sqlite.execute(sql, args)]
    def fetchone(self):
        return self.rows[0] if self.rows else None
    def fetchall(self):
        return self.rows


class _MySQLConnection:
    def __init__(self, path, identity):
        self.sqlite = sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True, check_same_thread=False)
        self.sqlite.row_factory = sqlite3.Row
        self.sqlite.execute('PRAGMA query_only=ON')
        self.identity, self.log, self.rolled_back = identity, [], False
    def cursor(self):
        return _MySQLCursor(self)
    def rollback(self):
        self.rolled_back = True
    def close(self):
        self.sqlite.close()


def test_mysql_detail_alias_reference_reads_and_index_aggregates_are_select_only(cnki_catalog, tmp_path, monkeypatch):
    from siftra.web import cnki
    _references_fixture(cnki_catalog)
    config = dict(cnki_catalog.config, mode='mysql', mysql={'database': 'thesis_catalog'})
    profile = tmp_path / 'mysql-reader.json'
    profile.write_text(json.dumps(config))
    connections = []
    def connect(**options):
        assert options['read_timeout'] == 8
        db = _MySQLConnection(config['index_path'], config['database_id'])
        connections.append(db)
        return db
    monkeypatch.setattr(cnki.pymysql, 'connect', connect)
    catalog = Catalog(profile)
    with TestClient(Starlette(routes=routes(catalog))) as client:
        assert client.get('/api/cnki/papers/1').json()['paper']['paper_id'] == '1'
        assert client.get('/api/cnki/resolve?id=d.cnki.synthetic.2024.000001').status_code == 200
        assert client.get('/api/cnki/papers/1/references').json()['total'] == 4
        assert client.get('/api/cnki/papers/1/references/2').json()['item']['target_kind'] == 'arxiv_paper'
        assert client.get('/api/cnki/papers?advisor=王立新').json()['total'] == 1
        assert client.get('/api/cnki/advisors').status_code == 200
        assert client.get('/api/cnki/overview').json()['indexed'] == 3
    assert connections and all(db.rolled_back for db in connections)
    assert all(sql.startswith(('SELECT ', 'SET ')) for db in connections for sql, _ in db.log)

    # Verify MariaDB 10.x fallback when MAX_EXECUTION_TIME raises errno 1193
    mariadb_conns = []
    def connect_mariadb(**options):
        db = _MySQLConnection(config['index_path'], config['database_id'])
        db.mariadb_mode = True
        mariadb_conns.append(db)
        return db
    monkeypatch.setattr(cnki.pymysql, 'connect', connect_mariadb)
    with TestClient(Starlette(routes=routes(Catalog(profile)))) as client:
        assert client.get('/api/cnki/papers/1').json()['paper']['paper_id'] == '1'
    assert any(sql == 'SET SESSION max_statement_time=8' for db in mariadb_conns for sql, _ in db.log)


def test_identity_failures_query_errors_and_no_implicit_database_creation(cnki_catalog, monkeypatch, tmp_path):
    from siftra.web import cnki
    cnki_catalog.config['database_id'] = 'wrong-id'
    with TestClient(Starlette(routes=routes(cnki_catalog))) as client:
        assert client.get('/api/cnki/papers').status_code == 503
    cnki_catalog.config['index_path'] = str(tmp_path / 'never-created.sqlite')
    with TestClient(Starlette(routes=routes(cnki_catalog))) as client:
        assert client.get('/api/cnki/papers').status_code == 503
    assert not Path(cnki_catalog.config['index_path']).exists()
    monkeypatch.setenv('SIFTRA_CNKI_READER_CONFIG', '')
    assert cnki.routes() == []


def test_malformed_database_document_is_service_failure(cnki_catalog):
    with sqlite3.connect(cnki_catalog.config['index_path']) as db:
        db.execute("UPDATE documents SET document='broken JSON' WHERE id=1")
    with TestClient(Starlette(routes=routes(cnki_catalog))) as client:
        assert client.get('/api/cnki/papers/1').status_code == 503


def native_rows(catalog, *, projected=False):
    records = (
        {
            "quote_count": 42, "download_count": 100, "pcsi": 1.6, "native_flags": ["excellent_thesis", "online_first"],
            "fund": "国家自然科学基金(62174056)",
            "funds": [{"name": "国家自然科学基金", "grant_no": "62174056", "level": "national"}],
            "fund_level": "national", "album": "信息科技", "special_topic": "微电子学", "sub_topic": "射频",
            "degree_type": "工学博士", "publish_date": "2024-06-15", "defense_date": "2024-05",
            "pages": "1-142", "page_count": 142, "file_size_kb": 1850, "issn_or_cn": "1234-5678",
        },
        {
            "quote_count": 0, "download_count": 1850, "native_flags": ["highly_cited"], "fund": "市科技基金",
            "fund_level": "provincial", "special_topic": "微电子学", "sub_topic": "数据转换器",
        },
        {"native_flags": ["hot_paper"], "special_topic": "半导体技术"},
    )
    with sqlite3.connect(catalog.config["index_path"]) as db:
        if projected:
            for name, declaration in _contract_module("schema").SQLITE_NATIVE_COLUMNS.items():
                db.execute(f"ALTER TABLE documents ADD COLUMN {name} {declaration}")
        for paper_id, attrs in enumerate(records, 1):
            doc = json.loads(db.execute("SELECT document FROM documents WHERE id=?", (paper_id,)).fetchone()[0])
            db.execute("UPDATE documents SET document=? WHERE id=?", (json.dumps({**doc, **attrs}), paper_id))
            if projected:
                columns = {key: attrs.get(key) for key in (
                    "quote_count", "download_count", "fund_level", "album", "special_topic", "sub_topic")}
                columns.update(has_fund=int(bool(attrs.get("fund"))), is_excellent=int(paper_id == 1),
                               is_online_first=int(paper_id == 1), is_highly_cited=int(paper_id == 2),
                               is_hot=int(paper_id == 3))
                db.execute("UPDATE documents SET " + ",".join(key + "=?" for key in columns) + " WHERE id=?",
                           (*columns.values(), paper_id))


@pytest.mark.parametrize("projected", [False, True])
def test_native_routes_sort_filter_count_and_detail(cnki_catalog, projected):
    native_rows(cnki_catalog, projected=projected)
    index_file = Path(cnki_catalog.config["index_path"])
    snapshot = index_file.read_bytes()
    with TestClient(Starlette(routes=routes(cnki_catalog))) as client:
        def search(**options):
            response = client.get("/api/cnki/papers", params=options)
            assert response.status_code == 200, response.text
            return response.json()
        def ids(**options):
            return [item["paper_id"] for item in search(**options)["items"]]
        assert ids(sort="cited") == ["1", "2", "3"]
        assert ids(sort="downloads") == ["2", "1", "3"]
        assert ids(sort="cited", cnki_flag="highly_cited,hot") == ["2", "3"]
        assert ids(cnki_flag="excellent") == ["1"]
        assert ids(cnki_flag="online_first") == ["1"]
        assert ids(fund_filter="any", sort="cited") == ["1", "2"]
        assert ids(fund_filter="nsfc", special_topic="信息科技") == ["1"]
        assert ids(fund_filter="national", special_topic="射频") == ["1"]
        assert ids(fund_filter="provincial", special_topic="微电子") == ["2"]
        assert ids(fund_filter="市科技") == ["2"]
        assert ids(fund_filter="' OR 1=1 --") == []
        cursor = search(limit=1, sort="cited")["next_cursor"]
        assert ids(cursor=cursor, limit=1, sort="cited") == ["2"]
        for invalid in (
            {"cnki_flag": "cmfd"}, {"cnki_flag": "hot,hot,hot,hot,hot"}, {"fund_filter": "x" * 81},
            {"special_topic": "y" * 81}, {"cursor": cursor, "sort": "cited", "fund_filter": "any"},
            {"cursor": cursor, "sort": "cited", "special_topic": "射频"},
            {"cursor": cursor, "sort": "cited", "cnki_flag": "hot"},
        ):
            assert client.get("/api/cnki/papers", params=invalid).status_code == 422
        combined = {
            "sort": "downloads", "cnki_flag": "excellent,highly_cited", "fund_filter": "any",
            "special_topic": "微电子学", "inst_tiers": "me_9", "inst_any": "上海交大,清华大学",
            "ic_tracks": "rf_mmwave,analog_power",
        }
        first = search(limit=1, **combined)
        assert first["items"][0]["paper_id"] == "2"
        assert ids(limit=1, cursor=first["next_cursor"], **combined) == ["1"]
        for change in ({"fund_filter": "nsfc"}, {"ic_tracks": "rf_mmwave"}):
            changed = client.get("/api/cnki/papers", params={**combined, **change, "cursor": first["next_cursor"]})
            assert changed.status_code == 422
        selected = search(**{**combined, "fund_filter": "nsfc"})["items"]
        assert [(row["quote_count"], row["institution_key"]) for row in selected] == [(42, "gshju")]
        assert selected[0]["ic_tracks"][0] == {"key": "rf_mmwave", "is_primary": True}

        stats = client.get("/api/cnki/overview").json()
        assert stats["flag_counts"] == {"excellent": 1, "highly_cited": 1, "hot": 1, "online_first": 1, "cmfd_total": 1}
        assert stats["fund_counts"] == {"any": 2, "national": 1, "nsfc": 1, "provincial": 1}
        assert stats["special_topics"] == [{"name": "微电子学", "count": 2}, {"name": "半导体技术", "count": 1}]
        doc = client.get("/api/cnki/papers/1").json()["paper"]
        assert (doc["quote_count"], doc["download_count"], doc["pcsi"]) == (42, 100, 1.6)
        assert (doc["publish_date"], doc["defense_date"], doc["file_size_kb"]) == ("2024-06-15", "2024-05", 1850)
        assert doc["funds"][0]["grant_no"] == "62174056" and doc["page_count"] == 142
        assert doc["advisor_ranks"] == [{"name": "王立新", "role": "primary"}]
        master = client.get("/api/cnki/papers/2").json()["paper"]
        assert master["source_database_label"] == "中国优秀硕士学位论文全文数据库"
        assert master["native_flags"] == ["highly_cited"]
    assert index_file.read_bytes() == snapshot


def test_taxonomy_mirror_is_byte_identical():
    from siftra.web import cnki_taxonomy

    root = Path(__file__).resolve().parents[2]
    backend = root / 'src' / 'siftra' / 'cnki' / 'ic_taxonomy.py'
    if not backend.is_file():
        backend = root / 'src' / 'cirdc' / 'cnki' / 'ic_taxonomy.py'
    assert Path(cnki_taxonomy.__file__).read_bytes() == backend.read_bytes()


@pytest.mark.parametrize('legacy', ['indexed', 'empty', 'missing'])
def test_cnki_taxonomy_routes_and_legacy_readonly_fallback(cnki_catalog, legacy):
    index = Path(cnki_catalog.config['index_path'])
    if legacy != 'indexed':
        with sqlite3.connect(index) as db:
            for table in ('paper_institution_tiers', 'paper_ic_tracks'):
                db.execute(('DROP TABLE ' if legacy == 'missing' else 'DELETE FROM ') + table)
    before = index.read_bytes()
    with TestClient(Starlette(routes=routes(cnki_catalog))) as client:
        overview = client.get('/api/cnki/overview').json()
        assert set(overview['tier_counts']) == set(VALID_INST_TIERS)
        assert set(overview['track_counts']) == set(VALID_IC_TRACKS)
        assert overview['tier_counts']['me_9'] == 3
        assert overview['track_counts']['analog_power'] == 2
        assert overview['tier_institutions']['cas_ic'] == []
        assert {i['inst_key'] for i in overview['tier_institutions']['me_9']} == {'gqhau', 'gfduu', 'gshju'}

        def search(**params):
            response = client.get('/api/cnki/papers', params=params)
            assert response.status_code == 200
            return {item['paper_id'] for item in response.json()['items']}

        assert search(inst_tiers='cas_ic,me_9', inst_any='gqhau,复旦大学', ic_tracks='rf_mmwave,analog_power') == {'2', '3'}
        assert search(inst_tiers='me_9', inst_any='上海交大,复旦大学', ic_tracks='rf_mmwave') == {'1'}
        assert search(inst_tiers='me_9', inst_any='Synthetic-Unit', degree='master') == {'2'}
        assert search(ic_tracks='rf_mmwave', q='低噪声放大器') == {'1'}
        assert search(inst_tiers='cas_ic', ic_tracks='rf_mmwave') == set()
        paper = client.get('/api/cnki/papers/1').json()['paper']
        assert paper['institution_key'] == 'gshju'
        assert paper['institution_tiers'] == ['me_9', 'me_28', 'ic_phd', 'proj_985', 'proj_211']
        assert paper['ic_tracks'][0] == {'key': 'rf_mmwave', 'is_primary': True}
        first = client.get('/api/cnki/papers', params={'limit': 1, 'inst_tiers': 'me_9,cas_ic'}).json()
        cursor = first['next_cursor']
        assert cursor and search(cursor=cursor, limit=1, inst_tiers='cas_ic,me_9')
        for invalid in ({'inst_tiers': 'unknown'}, {'ic_tracks': 'analog_power,'},
                        {'inst_any': ','.join(str(i) for i in range(33))}, {'inst_any': 'a' * 121},
                        {'cursor': cursor, 'inst_tiers': 'me_28'}):
            assert client.get('/api/cnki/papers', params=invalid).status_code == 422
    assert index.read_bytes() == before


def test_overview_single_pass_excludes_deleted_and_handles_nsfc_short_circuit(cnki_catalog):
    index = Path(cnki_catalog.config['index_path'])
    db = sqlite3.connect(index)
    try:
        existing = {row[1] for row in db.execute('PRAGMA table_info(documents)')}
        for column, definition in (
            ('unit_code', 'TEXT'),
            ('has_fund', 'INTEGER NOT NULL DEFAULT 0'),
            ('fund_level', 'TEXT'),
            ('is_excellent', 'INTEGER NOT NULL DEFAULT 0'),
        ):
            if column not in existing:
                db.execute(f'ALTER TABLE documents ADD COLUMN {column} {definition}')
        db.execute(
            'CREATE TABLE IF NOT EXISTS paper_institution_tiers ('
            'paper_id INTEGER NOT NULL, inst_key TEXT NOT NULL, tier_key TEXT NOT NULL, '
            'PRIMARY KEY(paper_id, tier_key))'
        )
        db.execute(
            'CREATE TABLE IF NOT EXISTS paper_ic_tracks ('
            'paper_id INTEGER NOT NULL, track_key TEXT NOT NULL, '
            'is_primary INTEGER NOT NULL DEFAULT 0, score INTEGER NOT NULL DEFAULT 0, '
            'PRIMARY KEY(paper_id, track_key))'
        )
        db.execute('DELETE FROM paper_institution_tiers')
        db.execute('DELETE FROM paper_ic_tracks')
        # Mark paper 3 (doctoral) as deleted while leaving stale taxonomy rows referencing it.
        db.execute('UPDATE documents SET deleted=1 WHERE id=3')
        db.execute("UPDATE documents SET unit_code='gshju', has_fund=1, fund_level='national' WHERE id=1")
        db.execute("UPDATE documents SET unit_code='gqhdu', has_fund=0 WHERE id=2")
        db.execute(
            "UPDATE documents SET document=json_set(document, '$.fund', '国家自然科学基金 62000001') WHERE id=1"
        )
        db.executemany(
            'INSERT INTO paper_institution_tiers(paper_id, inst_key, tier_key) VALUES (?,?,?)',
            [(1, 'gshju', 'me_9'), (3, 'gfddu', 'me_9'), (2, 'gqhdu', 'proj_985')],
        )
        db.executemany(
            'INSERT INTO paper_ic_tracks(paper_id, track_key, is_primary, score) VALUES (?,?,1,10)',
            [(1, 'rf_mmwave'), (3, 'rf_mmwave'), (2, 'analog_power')],
        )
        db.commit()
    finally:
        db.close()

    ov = cnki_catalog.overview()
    assert ov['indexed'] == 2
    assert ov['doctoral'] == 1 and ov['master'] == 1
    assert ov['fund_counts'] == {'any': 1, 'national': 1, 'nsfc': 1, 'provincial': 0}
    assert ov['tier_counts']['me_9'] == 1
    assert ov['tier_counts']['proj_985'] == 1
    assert ov['track_counts']['rf_mmwave'] == 1
    assert ov['track_counts']['analog_power'] == 1

    # When has_fund=0 for all active rows, nsfc short-circuits to 0 without scanning JSON.
    db = sqlite3.connect(index)
    try:
        db.execute('UPDATE documents SET has_fund=0, fund_level=NULL')
        db.commit()
    finally:
        db.close()
    ov_zero_fund = cnki_catalog.overview()
    assert ov_zero_fund['fund_counts'] == {'any': 0, 'national': 0, 'nsfc': 0, 'provincial': 0}

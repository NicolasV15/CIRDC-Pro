"""Reverse citations are scoped to the library and active citing snapshots."""
import json
import sqlite3
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient
from test_cnki_reader import _MySQLConnection
from test_cnki_reader import cnki_catalog as cnki_catalog  # noqa: PLC0414 - pytest fixture re-export

from siftra.web import cnki


@pytest.fixture
def references(cnki_catalog):
    with sqlite3.connect(cnki_catalog.config["index_path"]) as db:
        doc = json.loads(db.execute("SELECT document FROM documents WHERE id=1").fetchone()[0])
        doc["doi"] = " 10.1234/Thesis "
        db.execute("UPDATE documents SET document=? WHERE id=1", (json.dumps(doc),))
        db.execute("INSERT INTO cnki_reference_state(paper_id,state,version) VALUES(2,'ready','v2')")
        db.execute("INSERT INTO documents(id,cnki_id,deleted,document) VALUES(4,'CNKI:deleted',1,'{}')")
        db.executemany("""INSERT INTO cnki_references(paper_id,version,ordinal,target_kind,target_id,data)
                       VALUES(?,?,?,?,?,'{"text":"citation text"}')""",
                       [(2, "v1", 1, "cnki_paper", "1"), (2, "v2", 5, "cnki_paper", "1"),
                        (2, "v2", 3, "cnki_paper", "1"), (3, "v1", 2, "cnki_paper", "1"),
                        (3, "v1", 1, "ieee_paper", "1"), (1, "v1", 1, "cnki_paper", "1"),
                        (4, "v1", 1, "cnki_paper", "1")])
    return cnki_catalog


@pytest.mark.parametrize("mysql", [False, True])
def test_cited_by_active_scope_order_and_readonly(references, mysql, monkeypatch):
    config = references.config
    path = Path(config["index_path"])
    calls = []
    if mysql:
        def connect(**kwargs):
            connection = _MySQLConnection(str(path), config["database_id"])
            calls.append(connection)
            return connection
        monkeypatch.setattr(cnki.pymysql, "connect", connect)
        references = cnki.Catalog(dict(config, mode="mysql", mysql={"database": "theses"}))
    before = path.read_bytes()
    with TestClient(Starlette(routes=cnki.routes(references))) as client:
        url = "/api/cnki/papers/1/cited-by"
        response = client.get(url)
        assert response.status_code == 200
        result = response.json()
        assert result["paper_id"] == "1" and result["scope"] == "in_library"
        assert result["total"] == 2 and result["ieee_citing"] == []
        assert [(p["paper_id"], p["ref_index"], p["year"]) for p in result["cnki_citing"]] == [("3", 2, 2025), ("2", 3, 2023)]
        citing = result["cnki_citing"][0]
        assert citing["target_url"] == "/cnki/papers/3" and citing["source"] == "cnki"
        assert citing["authors"] == [citing["author"]] and citing["institution"] and citing["raw_text"] == "citation text"
        assert client.get("/api/cnki/papers/999/cited-by").status_code == 404
        assert client.post(url).status_code == 405
    if mysql:
        assert calls and all(c.rolled_back and ("SET TRANSACTION READ ONLY", ()) in c.log for c in calls)
        assert all(sql.startswith(("SELECT ", "SET ")) for c in calls for sql, _ in c.log)
    assert path.read_bytes() == before


@pytest.mark.parametrize(("table", "doi_source", "metadata"), [
    ("paper_references", "ref_doi", "papers"), ("references", "doi", "docs"), ("ieee_references", "data", None)])
def test_optional_ieee_reverse_doi(references, tmp_path, table, doi_source, metadata):
    path = tmp_path / "citations.sqlite"
    references.config["ieee_references_sqlite_path"] = str(path)
    with sqlite3.connect(path) as db:
        db.execute(f'CREATE TABLE "{table}"(number,version,ordinal,citing_title,citing_year,data{", "+doi_source if doi_source!="data" else ""})')
        db.execute("CREATE TABLE paper_reference_state(number,version)")
        db.execute("INSERT INTO paper_reference_state VALUES('8123','v2')")
        for version, ordinal, doi in (("v1", 1, "10.1234/THESIS"), ("v2", 2, "10.1234/THESIS"),
                                      ("v2", 3, "10.1234/THESIS"), ("v2", 4, "10.1234/unrelated")):
            ref = {"text": "IEEE reference"}
            values = ["8123", version, ordinal, "Source title", 2026]
            if doi_source == "data":
                ref["doi"] = doi
            values.append(json.dumps(ref))
            if doi_source != "data":
                values.append(doi)
            db.execute(f'INSERT INTO "{table}" VALUES({",".join("?" for _ in values)})', values)
        if metadata:
            db.execute(f"CREATE TABLE {metadata}(number,title,authors,year,publication,doi)")
            db.execute(f"INSERT INTO {metadata} VALUES('8123','Citing paper','A. Reader',2025,'Journal','10.1234/source')")
    cnki_path = Path(references.config["index_path"])
    before = path.read_bytes(), cnki_path.read_bytes()
    with TestClient(Starlette(routes=cnki.routes(references))) as client:
        value = client.get("/api/cnki/papers/1/cited-by").json()
        assert value["total"] == 3
        assert value["ieee_citing"] == [{"source": "ieee", "number": "8123", "paper_id": "8123", "ref_index": 2,
                "title": "Citing paper" if metadata else "Source title", "authors": "A. Reader" if metadata else "",
                "publication": "Journal" if metadata else "", "doi": "10.1234/source" if metadata else "",
                "year": 2025 if metadata else 2026, "raw_text": "IEEE reference", "target_url": "/papers/8123"}]
        assert client.get("/api/cnki/papers/2/cited-by").json()["ieee_citing"] == []
        missing = tmp_path / "absent.sqlite"
        references.config["ieee_references_sqlite_path"] = str(missing)
        assert client.get("/api/cnki/papers/1/cited-by").json()["ieee_citing"] == []
        assert not missing.exists()
    assert (path.read_bytes(), cnki_path.read_bytes()) == before

def test_ieee_papers_with_native_record_json(references, tmp_path):
    path = tmp_path / "native.sqlite"
    references.config["ieee_references_sqlite_path"] = str(path)
    doc = {"articleTitle": "Source paper", "publicationYear": "2024", "publicationTitle": "Synthetic journal",
           "authors": [{"preferredName": "A. Reader"}, {"firstName": "B.", "lastName": "Reader"}], "doi": "10.1234/other"}
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE papers(number PRIMARY KEY, data)")
        db.execute("INSERT INTO papers VALUES('101',?)", (json.dumps(doc),))
        db.execute("CREATE TABLE paper_references(number, version, ordinal, data)")
        db.execute("""INSERT INTO paper_references VALUES('101','v1',1,'{"doi":"10.1234/thesis","title":"Cited title"}')""")
    item, = references.cited_by(1)["ieee_citing"]
    assert (item["title"], item["authors"], item["year"]) == ("Source paper", "A. Reader; B. Reader", 2024)
    assert (item["publication"], item["raw_text"], item["doi"]) == ("Synthetic journal", "Cited title", "10.1234/other")

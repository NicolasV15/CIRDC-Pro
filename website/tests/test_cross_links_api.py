import json
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager

import pytest
from starlette.testclient import TestClient

from siftra.config import Config
from siftra.web import app, arxiv

SCHEMA = """CREATE TABLE paper_cross_links(
    source_kind TEXT NOT NULL, source_id TEXT NOT NULL,
    target_kind TEXT NOT NULL, target_id TEXT NOT NULL,
    relation_type TEXT NOT NULL CHECK(relation_type IN ('preprint_of','published_as','cites','cited_by')),
    match_method TEXT NOT NULL, confidence REAL NOT NULL CHECK(confidence BETWEEN 0 AND 1),
    evidence_json TEXT NOT NULL, verified INTEGER NOT NULL CHECK(verified IN (0,1)),
    updated_at REAL NOT NULL
)"""
IEEE = "/api/papers/12345678/cross-links"
ARXIV = "/api/arxiv/papers/41/cross-links"


def add(db, *, source=("ieee", "12345678"), target=("arxiv", "2401.12345"), relation="published_as",
        method="l1_doi_exact", confidence=1, verified=1, evidence=None):
    db.execute("INSERT INTO paper_cross_links VALUES (?,?,?,?,?,?,?,?,?,?)",
               (*source, *target, relation, method, confidence, json.dumps(evidence), verified, 1.0))
    db.commit()


@pytest.fixture
def fixture_catalog(monkeypatch):
    class Cursor:
        def execute(self, sql, identifiers):
            assert sql.startswith("SELECT ")
            assert "p.arxiv_id IN" in sql and "p.deleted=0" in sql
            assert identifiers == ["2401.12345", "hep-th/9901001"]

        def fetchall(self):
            return [{"id": 41, "arxiv_id": "2401.12345", "title": "A precision amplifier",
                     "submitted_at": "null", "version_date": "Tue, 02 Jan 2024 20:03:04 GMT"}]

    class Catalog(arxiv.Catalog):
        def __init__(self):
            pass

        @contextmanager
        def connection(self):
            yield Cursor()

        def paper(self, *, paper_id):
            if paper_id == 41:
                return {"paper_id": "41", "arxiv_id": "arXiv:2401.12345v3"}
            if paper_id == 42:
                return {"paper_id": "42", "arxiv_id": "hep-th/9901001V2", "deleted": True}
            return None

    catalog = Catalog()
    monkeypatch.setattr(arxiv, "configured_catalog", lambda: catalog)
    return catalog


@pytest.fixture
def site(tmp_path, monkeypatch, fixture_catalog):
    for variable in ("SIFTRA_CROSS_LINKS_DB", "SIFTRA_CNKI_READER_CONFIG", "SIFTRA_WEB_VISITS_FILE"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("SIFTRA_WEB_STATE", str(tmp_path / "site"))
    return Config(tmp_path, tmp_path / "runtime", {})


@pytest.fixture
def client(site):
    with TestClient(app.create_app(site, reader_auth="public")) as browser:
        yield browser


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "fixture?links.sqlite"
    monkeypatch.setenv("SIFTRA_CROSS_LINKS_DB", str(path))
    return path


@pytest.mark.parametrize("configuration", [None, "", "   ", "missing", "missing_table", "wal_missing_table"])
def test_optional_database_is_silent_and_does_not_create_files(client, db_path, monkeypatch, configuration):
    if configuration is None:
        monkeypatch.delenv("SIFTRA_CROSS_LINKS_DB")
    elif configuration in ("", "   "):
        monkeypatch.setenv("SIFTRA_CROSS_LINKS_DB", configuration)
    elif configuration.endswith("missing_table"):
        with closing(sqlite3.connect(db_path)) as db:
            if configuration.startswith("wal"):
                db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE producer_metadata(value TEXT)")
    for endpoint in (IEEE, ARXIV):
        result = client.get(endpoint)
        assert result.status_code == 200 and result.json()["links"] == []
    expected = [db_path.name] if configuration and configuration.endswith("missing_table") else []
    assert [p.name for p in db_path.parent.glob(db_path.name.replace("?", "[?]") + "*")] == expected


def test_only_verified_rows_are_visible(client, db_path):
    with closing(sqlite3.connect(db_path)) as db:
        db.execute(SCHEMA)
        add(db, verified=0, confidence=0.8)
        add(db, source=("arxiv", "2401.12345"), target=("ieee", "12345678"),
            relation="preprint_of", verified=0, confidence=0.8)
    assert client.get(IEEE).json()["links"] == []
    assert client.get(ARXIV).json()["links"] == []


def test_bidirectional_catalog_enrichment_and_safe_evidence(client, db_path, monkeypatch):
    class ReadOnlyStore:
        def __init__(self, config):
            pass

        def execute(self, sql, args):
            assert sql == "SELECT number,data FROM papers WHERE number IN (%s,%s)"
            assert args == ("12345678", "87654321")
            return [{"number": "12345678", "data": json.dumps({"articleTitle": "Amplifier measurements",
                    "publicationYear": "2025", "publicationTitle": "Example Journal", "pdf_path": "internal.pdf"})}]

        def close(self):
            pass

    monkeypatch.setattr(app, "Store", ReadOnlyStore)
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(SCHEMA)
        add(db, evidence={"doi": "10.1109/EXAMPLE.1234", "path": "../fixture.json", "token": "secret-fixture"})
        add(db, target=("arxiv", "hep-th/9901001"), method="private/value", confidence=0.99,
            evidence={"doi": "10.1109/private/fixture.json"})
        add(db, target=("arxiv", "2401.12345"), relation="cites", method="l1_explicit_arxiv_ref",
            evidence={"raw_token": "arXiv:2401.12345"})
        add(db, target=("arxiv", "2401.12345v3"))
        add(db, target=("arxiv", "../../fixture.json"))
        add(db, target=("ieee", "١٢٣٤"))
        add(db, target=("cnki", "CNKI:fixture-1234"), relation="cited_by")
        add(db, target=("cnki", "CNKI:../fixture"))
        add(db, source=("arxiv", "2401.12345"), target=("ieee", "12345678"), relation="preprint_of",
            method="l1_journal_ref_doi", evidence={"field": "journal_ref", "raw_token": "10.1109/journal.7"})
        add(db, source=("arxiv", "2401.12345"), target=("ieee", "87654321"), relation="preprint_of",
            method="l2_title_author_fingerprint", confidence=0.98)

    before = db_path.read_bytes()
    result = client.get(IEEE)
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    assert not any(value in result.text for value in ("evidence_json", "fixture.json", "secret-fixture", "private/value"))
    links = result.json()["links"]
    assert [link["relation_type"] for link in links] == ["published_as", "published_as", "cited_by", "cites"]
    assert links[0] == {"target_kind": "arxiv", "target_id": "2401.12345", "verified": 1,
                        "relation_type": "published_as", "match_method": "l1_doi_exact", "confidence": 1,
                        "doi": "10.1109/EXAMPLE.1234", "target_paper_id": "41", "target_title": "A precision amplifier",
                        "target_year": 2024, "target_submitted_at": "2024-01-02T20:03:04+00:00"}
    assert links[1] == {"target_kind": "arxiv", "target_id": "hep-th/9901001", "verified": 1,
                        "relation_type": "published_as", "match_method": "verified", "confidence": 0.99}
    result = client.get(ARXIV)
    assert result.status_code == 200
    links = result.json()["links"]
    assert links[0] == {"target_kind": "ieee", "target_id": "12345678", "verified": 1,
                        "relation_type": "preprint_of", "match_method": "l1_journal_ref_doi", "confidence": 1,
                        "doi": "10.1109/journal.7", "target_title": "Amplifier measurements",
                        "target_year": 2025, "target_publication": "Example Journal"}
    assert links[1]["target_id"] == "87654321" and "target_title" not in links[1]
    assert db_path.read_bytes() == before
    assert not db_path.with_name(db_path.name + "-wal").exists()
    assert not db_path.with_name(db_path.name + "-shm").exists()


def test_unconfigured_catalog_preserves_ieee_links(site, db_path, monkeypatch):
    monkeypatch.setattr(arxiv, "configured_catalog", lambda: None)
    with closing(sqlite3.connect(db_path)) as db:
        db.execute(SCHEMA)
        add(db)
    with TestClient(app.create_app(site, reader_auth="public")) as client:
        result = client.get(IEEE)
        assert result.status_code == 200
        assert result.json()["links"][0]["target_id"] == "2401.12345"
        assert "target_paper_id" not in result.json()["links"][0]
        assert client.get(ARXIV).status_code == 404


def test_invalid_and_missing_sources_and_read_only_route(client):
    for number in ("abc", "123.4", "１", "0" * 65):
        assert client.get(f"/api/papers/{number}/cross-links").status_code == 400
    for paper_id in ("x", "-1", "0", "42", "99", str(2**64)):
        assert client.get(f"/api/arxiv/papers/{paper_id}/cross-links").status_code == 404
    for endpoint in (IEEE, ARXIV):
        assert client.post(endpoint).status_code == 405


def test_requests_do_not_write_reader_visit_telemetry(site, tmp_path, monkeypatch):
    visits = tmp_path / "visitors.sqlite"
    monkeypatch.setenv("SIFTRA_WEB_VISITS_FILE", str(visits))
    with TestClient(app.create_app(site, reader_auth="public"), client=("192.0.2.10", 1234)) as client:
        before = visits.read_bytes()
        assert client.get(IEEE).status_code == 200
        assert client.get(ARXIV).status_code == 200
        assert visits.read_bytes() == before


def test_corrupt_or_locked_database_returns_public_error(client, db_path):
    db_path.write_text("not a database")
    result = client.get(IEEE)
    assert result.status_code == 503 and result.json()["error"] == "cross_links_unavailable"
    db_path.unlink()
    with closing(sqlite3.connect(db_path)) as writer:
        writer.execute(SCHEMA)
        writer.execute("BEGIN EXCLUSIVE")
        result = client.get(IEEE)
        assert result.status_code == 503 and result.json()["error"] == "cross_links_unavailable"


@pytest.mark.skipif(sys.platform != "linux", reason="Live WAL uses Linux open-file-description locks")
def test_active_wal_reads_existing_sidecars_without_changing_database(site, db_path, monkeypatch):
    monkeypatch.setattr(arxiv, "configured_catalog", lambda: None)
    row = ("ieee", "12345678", "arxiv", "2401.12345", "published_as", "l1_doi_exact", 1, "{}", 1, 1.0)
    writer = """
import json, sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute('PRAGMA journal_mode=WAL')
    db.execute(sys.argv[2])
    db.execute('INSERT INTO paper_cross_links VALUES (?,?,?,?,?,?,?,?,?,?)', json.loads(sys.argv[3]))
    db.commit()
    print('ready', flush=True)
    sys.stdin.readline()
db.close()
"""
    with subprocess.Popen([sys.executable, "-c", writer, str(db_path), SCHEMA, json.dumps(row)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
        try:
            assert process.stdout.readline().strip() == "ready"
            assert_live_wal_is_readonly(site, db_path)
        finally:
            process.communicate("close\n", timeout=5)
        assert process.returncode == 0


def assert_live_wal_is_readonly(site, db_path):
    paths = [db_path, db_path.with_name(db_path.name + "-wal"), db_path.with_name(db_path.name + "-shm")]
    before = [path.read_bytes() for path in paths]
    with TestClient(app.create_app(site, reader_auth="public")) as client:
        result = client.get(IEEE)
    assert result.status_code == 200 and result.json()["links"][0]["target_id"] == "2401.12345"
    assert [path.read_bytes() for path in paths] == before

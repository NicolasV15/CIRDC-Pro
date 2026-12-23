"""Tests for CNKI resource availability SQLite projection and filesystem decoupling."""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pymupdf as fitz
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient
from test_cnki_reader import cnki_catalog as cnki_catalog  # noqa: PLC0414 - pytest fixture re-export

from siftra.web import cnki, cnki_resource_index as ridx, cnki_resources
from siftra.web.cnki_bundle.builder import build_bundle
from siftra.web.cnki_bundle.cli import main as bundle_cli_main


def _make_pdf(path: Path, pages: int = 2) -> None:
    with fitz.open() as pdf:
        for i in range(pages):
            page = pdf.new_page(width=200, height=240)
            page.insert_text((20, 30), f"Synthetic page {i + 1}")
        pdf.set_toc([[1, "Chapter 1", 1]])
        pdf.save(path)


def _snapshot(root: Path) -> dict:
    if not root.exists():
        return {}
    out = {}
    for p in root.rglob("*"):
        if p.is_symlink():
            out[str(p.relative_to(root))] = ("symlink", os.readlink(p))
        elif p.is_file():
            st = p.stat()
            out[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
    return out


def test_projection_scales_past_10000_without_ready_ids_or_listing_limit(cnki_catalog, tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    (raw / "papers").mkdir(parents=True)
    db_path = ridx.resource_index_path(raw)
    now = datetime.now(timezone.utc).isoformat()
    with ridx._writer(db_path) as db:
        rows = [
            (
                "CDFD:1024839201.nh", 1, "CDFD", "1024839201.nh", "ready", 1,
                "ready", "missing", "ready", "a" * 32, "PDF", 3, None, 100, "0" * 64, now,
            ),
            (
                "CMFD:1023718402.nh", 2, "CMFD", "1023718402.nh", "ready", 0,
                "ready", "missing", "not_configured", "b" * 32, "PDF", 1, None, 100, "1" * 64, now,
            ),
        ]
        rows.extend(
            (
                f"CDFD:scale-{i:06d}.nh", 1000 + i, "CDFD", f"scale-{i:06d}.nh", "ready", 0,
                "ready", "missing", "not_configured", None, "PDF", 0, None, 100, "2" * 64, now,
            )
            for i in range(10050)
        )
        with db:
            db.executemany(ridx._UPSERT_SQL, rows)
            ridx._save_meta(db, raw, synced=True, stamp=now)

    provider = cnki_resources.LocalBundleProvider(raw)
    cnki_catalog.resources = provider
    cnki_catalog.config["raw_root"] = str(raw)

    def forbidden_ready_ids(_self):
        raise AssertionError("ready_ids() must not be called when projection is active")

    def forbidden_summary(_self, _paper):
        raise AssertionError("summary() must not be called during projected metadata search")

    monkeypatch.setattr(cnki_resources.LocalBundleProvider, "ready_ids", forbidden_ready_ids)
    monkeypatch.setattr(cnki_resources.LocalBundleProvider, "summary", forbidden_summary)

    before = _snapshot(raw)
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        all_resp = client.get("/api/cnki/papers")
        assert all_resp.status_code == 200
        all_data = all_resp.json()
        assert all_data["total"] == 3
        assert all_data["resource_projection"]["state"] == "ready"
        assert all_data["resource_projection"]["ready_bundles"] == 10052

        ready_resp = client.get("/api/cnki/papers?has_fulltext=1")
        assert ready_resp.status_code == 200
        ready_data = ready_resp.json()
        assert ready_data["total"] == 2
        assert {item["paper_id"] for item in ready_data["items"]} == {"1", "2"}
        by_id = {item["paper_id"]: item for item in ready_data["items"]}
        assert by_id["1"]["has_document"] is True and by_id["1"]["resources"]["resources"]["document"]["version"] == "a" * 32
        assert by_id["2"]["has_document"] is False and by_id["2"]["resources"]["resources"]["pdf"]["state"] == "ready"

        unready_resp = client.get("/api/cnki/papers?has_fulltext=0")
        assert unready_resp.status_code == 200
        assert [item["paper_id"] for item in unready_resp.json()["items"]] == ["3"]

        overview = client.get("/api/cnki/overview")
        assert overview.status_code == 200
        ov = overview.json()
        assert ov["fulltext_ready"] == ov["fulltext_ready_total"] == 2
        assert ov["resource_projection"]["state"] == "ready"
        assert ov["resource_projection"]["ready_bundles"] == 10052
        assert ov["resource_projection"]["corrupt_bundles"] == 0

    assert _snapshot(raw) == before
    assert not list(raw.glob("cnki-resources.sqlite-*"))

    # projected_summaries() batch helper returns matching summaries without disk scans.
    summaries = provider.projected_summaries([
        {"paper_id": "1", "cnki_id": "CDFD:1024839201.nh"},
        {"paper_id": "3", "cnki_id": "CDFD:1025910003.nh"},
    ])
    assert summaries["CDFD:1024839201.nh"]["state"] == "ready"
    assert summaries["CDFD:1024839201.nh"]["reading_ready"] is True
    assert summaries["CDFD:1025910003.nh"]["state"] == "missing"


def test_corrupt_bundle_isolation_in_sync_search_overview_and_detail(cnki_catalog, tmp_path, monkeypatch):
    source, raw = tmp_path / "source.pdf", tmp_path / "raw"
    _make_pdf(source)
    build_bundle(source, raw, {"cnki_id": "CDFD:1024839201.nh", "paper_id": 1})
    built2 = build_bundle(source, raw, {"cnki_id": "CMFD:1023718402.nh", "paper_id": 2})

    # Corrupt bundle 2 manifest with invalid JSON, plus add a symlinked rogue entry under CDFD.
    (Path(built2["bundle"]) / "manifest.json").write_text("{corrupt json", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (raw / "papers" / "CDFD" / "rogue-link").symlink_to(outside, target_is_directory=True)

    sync_res = ridx.sync_resource_projection(raw)
    assert sync_res["status"] == "complete"
    assert sync_res["ready"] == 1
    assert sync_res["corrupt"] == 2

    provider = cnki_resources.LocalBundleProvider(raw)
    cnki_catalog.resources = provider
    cnki_catalog.config["raw_root"] = str(raw)
    monkeypatch.setattr(
        cnki_resources.LocalBundleProvider,
        "ready_ids",
        lambda _self: (_ for _ in ()).throw(AssertionError("ready_ids must not run")),
    )

    before = _snapshot(raw)
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        # Search succeeds and isolates the corrupt bundle while serving valid items.
        search = client.get("/api/cnki/papers").json()
        assert search["total"] == 3
        items = {item["paper_id"]: item for item in search["items"]}
        assert items["1"]["has_fulltext"] is True and items["1"]["resources"]["state"] == "ready"
        assert items["2"]["has_fulltext"] is False
        assert items["2"]["resources"]["state"] == "unavailable"
        assert items["2"]["resources"]["reading_ready"] is False
        assert items["2"]["resources"]["error"] == "invalid_bundle_json"
        assert items["3"]["resources"]["state"] == "missing"

        # has_fulltext=1 returns only the healthy bundle.
        ft = client.get("/api/cnki/papers?has_fulltext=1").json()
        assert ft["total"] == 1 and ft["items"][0]["paper_id"] == "1"

        # overview reports healthy count and corrupt_bundles count.
        ov = client.get("/api/cnki/overview").json()
        assert ov["fulltext_ready"] == 1
        assert ov["resource_projection"]["corrupt_bundles"] == 2

        # Single-paper detail isolates live summary failure instead of returning 503.
        detail2 = client.get("/api/cnki/papers/2")
        assert detail2.status_code == 200
        res2 = detail2.json()["paper"]["resources"]
        assert res2["state"] == "unavailable"
        assert res2["reading_ready"] is False
        assert res2["error"] == "invalid_bundle_json"

        # Actual resource endpoint still strictly fails with 503 for corrupt manifest.
        assert client.get("/api/cnki/papers/2/resources").status_code == 503
        # Healthy paper PDF still verifies and streams normally.
        assert client.get("/api/cnki/papers/1/files/pdf").status_code == 200

    assert _snapshot(raw) == before


def test_lifecycle_add_invalidate_remove_republish_cli_and_mountpoint_guard(cnki_catalog, tmp_path, capsys):
    source, raw = tmp_path / "source.pdf", tmp_path / "raw"
    _make_pdf(source)
    provider = cnki_resources.LocalBundleProvider(raw)
    cnki_catalog.resources = provider
    cnki_catalog.config["raw_root"] = str(raw)

    # 1. Publish via build_bundle without full-sync baseline -> projection created as stale (synced_at is None).
    built = build_bundle(source, raw, {"cnki_id": "CDFD:1024839201.nh", "paper_id": 1})
    bundle_dir = Path(built["bundle"])
    initial_status = ridx.projection_status(raw)
    assert initial_status["state"] == "stale" and initial_status["synced_at"] is None

    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        assert client.get("/api/cnki/papers?has_fulltext=1").json()["total"] == 1
        assert client.get("/api/cnki/overview").json()["fulltext_ready"] == 1

    # 2. Invalidate underlying PDF on disk -> live /files/pdf immediately fails, sync updates projection.
    (bundle_dir / "original" / "paper.pdf").unlink()
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        assert client.get("/api/cnki/papers/1/files/pdf").status_code == 404
        assert client.get("/api/cnki/papers/1/resources").json()["state"] == "missing"

    assert bundle_cli_main(["sync-resources", "--raw-root", str(raw)]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["status"] == "complete" and cli_out["ready"] == 0 and cli_out["missing"] == 1

    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        assert client.get("/api/cnki/papers?has_fulltext=1").json()["total"] == 0
        assert client.get("/api/cnki/overview").json()["fulltext_ready"] == 0

    # 3. Remove bundle directory and sync via python -m siftra.web.cnki_resource_index sync.
    shutil.rmtree(bundle_dir)
    profile = tmp_path / "reader.json"
    profile.write_text(json.dumps({"raw_root": str(raw)}), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "siftra.web.cnki_resource_index", "--config", str(profile), "sync"],
        env={**os.environ, "PYTHONPATH": str(Path(ridx.__file__).resolve().parents[2])},
        capture_output=True, text=True, check=True, timeout=30,
    )
    mod_out = json.loads(proc.stdout)
    assert mod_out["removed"] == 1 and mod_out["total"] == 0

    # 4. Republish via build_bundle -> immediately ready again, and zero-write GET check.
    build_bundle(source, raw, {"cnki_id": "CDFD:1024839201.nh", "paper_id": 1})
    before = _snapshot(raw)
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        assert client.get("/api/cnki/papers?has_fulltext=1").json()["total"] == 1
        assert client.get("/api/cnki/overview").json()["fulltext_ready"] == 1
        assert client.get("/api/cnki/papers/1/files/pdf").status_code == 200
    assert _snapshot(raw) == before
    assert not list(raw.glob("cnki-resources.sqlite-*"))

    # 5. Empty mountpoint protection: removing raw/papers must not wipe existing projection unless --force.
    shutil.rmtree(raw / "papers")
    with pytest.raises(ValueError, match="empty_mountpoint_guard"):
        ridx.sync_resource_projection(raw)
    vanished_status = ridx.projection_status(raw)
    assert vanished_status["ready_bundles"] == 1 and vanished_status["state"] == "stale"

    forced = ridx.sync_resource_projection(raw, force=True)
    assert forced["removed"] == 1 and forced["total"] == 0


def test_projection_missing_stale_unavailable_not_configured_and_external(cnki_catalog, tmp_path, monkeypatch):
    # A. Metadata-only deployment (raw_root=None)
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        ov = client.get("/api/cnki/overview").json()
        assert ov["fulltext_ready"] == 0
        assert ov["resource_projection"]["state"] == "not_configured"
        res_yes = client.get("/api/cnki/papers?has_fulltext=1").json()
        assert res_yes["total"] == 0 and res_yes["resource_projection"]["state"] == "not_configured"
        res_no = client.get("/api/cnki/papers?has_fulltext=0").json()
        assert res_no["total"] == 3

    # B. Configured raw_root that does not exist yet (empty library compatibility)
    raw = tmp_path / "raw"
    cnki_catalog.resources = cnki_resources.LocalBundleProvider(raw)
    cnki_catalog.config["raw_root"] = str(raw)
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        assert client.get("/api/cnki/papers?has_fulltext=1").json()["total"] == 0
        ov = client.get("/api/cnki/overview").json()
        assert ov["fulltext_ready"] == 0 and ov["resource_projection"]["state"] == "missing"
        assert not raw.exists()

    # C. Bundles exist on disk, but projection DB is missing -> GET never creates DB; has_fulltext -> 503.
    source = tmp_path / "source.pdf"
    _make_pdf(source)
    build_bundle(source, raw, {"cnki_id": "CDFD:1024839201.nh", "paper_id": 1})
    built2 = build_bundle(source, raw, {"cnki_id": "CMFD:1023718402.nh", "paper_id": 2})
    (Path(built2["bundle"]) / "manifest.json").write_text("not-json", encoding="utf-8")

    db_path = ridx.resource_index_path(raw)
    db_path.unlink()
    db_path.with_suffix(".lock").unlink(missing_ok=True)

    monkeypatch.setattr(
        cnki_resources.LocalBundleProvider,
        "ready_ids",
        lambda _self: (_ for _ in ()).throw(AssertionError("must never fall back to ready_ids")),
    )
    before_missing = _snapshot(raw)
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        # Ordinary search without has_fulltext still succeeds with isolated fallback and marks missing.
        plain = client.get("/api/cnki/papers")
        assert plain.status_code == 200
        plain_data = plain.json()
        assert plain_data["total"] == 3
        assert plain_data["resource_projection"]["state"] == "missing"
        items = {item["paper_id"]: item for item in plain_data["items"]}
        assert items["1"]["resources"]["state"] == "ready"
        assert items["2"]["resources"]["state"] == "unavailable"
        assert items["2"]["resources"]["error"] == "invalid_bundle_json"

        # overview reports missing without fabricating a fake completed count.
        ov_missing = client.get("/api/cnki/overview").json()
        assert ov_missing["resource_projection"]["state"] == "missing"
        assert ov_missing["fulltext_ready"] is None and ov_missing["fulltext_ready_total"] is None

        # has_fulltext filter fails explicitly with 503 resource_projection_missing.
        for val in ("1", "0"):
            resp = client.get(f"/api/cnki/papers?has_fulltext={val}")
            assert resp.status_code == 503
            assert resp.json() == {"error": "resource_projection_missing"}
    assert _snapshot(raw) == before_missing
    assert not db_path.exists()

    # D. Stale projection detection via lightweight stat() without writing on GET.
    ridx.sync_resource_projection(raw)
    assert ridx.projection_status(raw)["state"] == "ready"
    future = time.time() + 120
    os.utime(raw / "papers" / "CDFD", (future, future))
    assert ridx.projection_status(raw)["state"] == "stale"

    before_stale = _snapshot(raw)
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        stale_search = client.get("/api/cnki/papers?has_fulltext=1")
        assert stale_search.status_code == 200
        assert stale_search.json()["total"] == 1
        assert stale_search.json()["resource_projection"]["state"] == "stale"
        stale_ov = client.get("/api/cnki/overview").json()
        assert stale_ov["fulltext_ready"] == 1
        assert stale_ov["resource_projection"]["state"] == "stale"
    assert _snapshot(raw) == before_stale

    # E. Unavailable projection (corrupt SQLite file).
    db_path.write_bytes(b"not a valid sqlite database")
    assert ridx.projection_status(raw)["state"] == "unavailable"
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        resp = client.get("/api/cnki/papers?has_fulltext=1")
        assert resp.status_code == 503 and resp.json() == {"error": "resource_projection_unavailable"}
        ov_unavail = client.get("/api/cnki/overview").json()
        assert ov_unavail["resource_projection"]["state"] == "unavailable"
        assert ov_unavail["fulltext_ready"] is None
        plain_unavail = client.get("/api/cnki/papers")
        assert plain_unavail.status_code == 200
        assert plain_unavail.json()["resource_projection"]["state"] == "unavailable"

    # Writer guard refuses to overwrite a foreign SQLite database.
    foreign = tmp_path / "foreign.sqlite"
    with sqlite3.connect(foreign) as fdb:
        fdb.execute("CREATE TABLE other(id INTEGER PRIMARY KEY)")
    with pytest.raises(ValueError, match="not_cnki_resource_projection"):
        ridx.sync_resource_projection(raw, projection_path=foreign)

    # F. External / custom provider preserves summary()/ready_ids() protocol and marks state='external'.
    class ExternalProvider:
        def ready_ids(self):
            return ["CDFD:1024839201.nh"]

        def summary(self, paper):
            if paper["cnki_id"] == "CMFD:1023718402.nh":
                raise cnki_resources.ResourceError("external_backend_error", 503)
            ready = paper["cnki_id"] == "CDFD:1024839201.nh"
            state = "ready" if ready else "missing"
            return {
                "state": state, "reading_ready": ready, "source_format": "PDF" if ready else None, "toc_count": 0,
                "resources": {"caj": {"state": "missing"}, "pdf": {"state": state}, "document": {"state": state, "version": None}},
            }

    cnki_catalog.resources = ExternalProvider()
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        ov_ext = client.get("/api/cnki/overview").json()
        assert ov_ext["fulltext_ready"] == 1
        assert ov_ext["resource_projection"]["state"] == "external"
        ft_ext = client.get("/api/cnki/papers?has_fulltext=1").json()
        assert ft_ext["total"] == 1 and ft_ext["resource_projection"]["state"] == "external"
        all_ext = client.get("/api/cnki/papers").json()
        ext_items = {item["paper_id"]: item for item in all_ext["items"]}
        assert ext_items["2"]["resources"]["state"] == "unavailable"
        assert ext_items["2"]["resources"]["error"] == "external_backend_error"


def test_custom_resource_index_path_config_and_remove_helper(cnki_catalog, tmp_path):
    source = tmp_path / "source.pdf"
    raw = tmp_path / "raw"
    custom_proj = tmp_path / "projections" / "custom-resources.sqlite"
    _make_pdf(source)

    build_bundle(source, raw, {"cnki_id": "CDFD:1024839201.nh", "paper_id": 1}, resource_index_path=custom_proj)
    assert custom_proj.is_file()
    assert not (raw / "cnki-resources.sqlite").exists()

    config = dict(cnki_catalog.config, raw_root=str(raw), resource_index_path=str(custom_proj))
    catalog = cnki.Catalog(config)
    assert catalog.overview()["fulltext_ready"] == 1
    assert catalog.search("", has_fulltext="1")["total"] == 1

    removed = ridx.remove_bundle_projection(raw, "CDFD:1024839201.nh", projection_path=custom_proj)
    assert removed["removed"] == 1
    assert catalog.search("", has_fulltext="1")["total"] == 0

    # New directory dropped directly under papers/CDFD without sync marks projection stale immediately.
    build_bundle(source, raw, {"cnki_id": "CDFD:1024839201.nh", "paper_id": 1}, resource_index_path=custom_proj)
    ridx.sync_resource_projection(raw, projection_path=custom_proj)
    assert ridx.projection_status(raw, projection_path=custom_proj)["state"] == "ready"
    rogue_dir = raw / "papers" / "CDFD" / "unindexed.nh"
    rogue_dir.mkdir()
    assert ridx.projection_status(raw, projection_path=custom_proj)["state"] == "stale"

    # Syncing captures the missing-manifest bundle as corrupt without aborting, and removing target via upsert cleans up.
    synced = ridx.sync_resource_projection(raw, projection_path=custom_proj)
    assert synced["ready"] == 1 and synced["corrupt"] == 1
    shutil.rmtree(rogue_dir)
    cleaned = ridx.upsert_bundle_projection(raw, rogue_dir, projection_path=custom_proj)
    assert cleaned["status"] == "removed"
    assert ridx.projection_status(raw, projection_path=custom_proj)["corrupt_bundles"] == 0


def test_single_upsert_without_full_sync_baseline_is_stale_until_synced(cnki_catalog, tmp_path):
    source, raw = tmp_path / "source.pdf", tmp_path / "raw"
    _make_pdf(source)
    # Pre-existing legacy bundle on disk before projection DB existed.
    build_bundle(source, raw, {"cnki_id": "CDFD:1024839201.nh", "paper_id": 1})
    db_path = ridx.resource_index_path(raw)
    db_path.unlink()
    db_path.with_suffix(".lock").unlink(missing_ok=True)

    # Single-paper upsert creates a partial projection without synced_at baseline -> must be stale, not ready.
    build_bundle(source, raw, {"cnki_id": "CMFD:1023718402.nh", "paper_id": 2})
    status = ridx.projection_status(raw)
    assert status["state"] == "stale"
    assert status["synced_at"] is None
    assert status["ready_bundles"] == 1

    cnki_catalog.resources = cnki_resources.LocalBundleProvider(raw)
    cnki_catalog.config["raw_root"] = str(raw)
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        ov = client.get("/api/cnki/overview").json()
        assert ov["resource_projection"]["state"] == "stale"
        assert ov["resource_projection"]["synced_at"] is None

    # Full sync establishes baseline; subsequent single upserts preserve synced_at and remain ready.
    synced = ridx.sync_resource_projection(raw)
    assert synced["status"] == "complete" and synced["ready"] == 2
    assert ridx.projection_status(raw)["state"] == "ready"
    baseline = ridx.projection_status(raw)["synced_at"]
    assert baseline

    build_bundle(source, raw, {"cnki_id": "CDFD:1025910003.nh", "paper_id": 3})
    after = ridx.projection_status(raw)
    assert after["state"] == "ready"
    assert after["synced_at"] == baseline
    assert after["ready_bundles"] == 3
    build_bundle(source, raw, {"cnki_id": "CDMD:1025910004.nh", "paper_id": 4})
    cross = ridx.projection_status(raw)
    assert cross["state"] == "ready" and cross["synced_at"] == baseline


@pytest.mark.parametrize("namespace", ["CDFD", "CMFD"])
@pytest.mark.parametrize("operation", ["publish", "remove", "missing_target"])
def test_projection_drift_survives_incremental_changes(tmp_path, namespace, operation):
    source, raw = tmp_path / "source.pdf", tmp_path / "raw"
    _make_pdf(source)
    paper = {"cnki_id": "CDFD:1024839201.nh", "paper_id": 1}
    target = Path(build_bundle(source, raw, paper)["bundle"])
    baseline = ridx.sync_resource_projection(raw)["synced_at"]
    (raw / "papers" / namespace / "unindexed.nh").mkdir(parents=True)
    assert ridx.projection_status(raw)["state"] == "stale"
    if operation == "publish":
        build_bundle(source, raw, {"cnki_id": "CDFD:1025910003.nh", "paper_id": 3})
    elif operation == "remove":
        assert ridx.remove_bundle_projection(raw, paper["cnki_id"])["removed"] == 1
    else:
        shutil.rmtree(target)
        assert ridx.upsert_bundle_projection(raw, target)["status"] == "removed"
    status = ridx.projection_status(raw)
    assert status["state"] == "stale" and status["synced_at"] == baseline
    build_bundle(source, raw, paper)
    assert ridx.projection_status(raw)["state"] == "stale"
    assert ridx.sync_resource_projection(raw)["corrupt"] == 1
    assert ridx.projection_status(raw)["state"] == "ready"


def test_projection_status_rejects_missing_raw_root_or_vanished_papers_dir(cnki_catalog, tmp_path):
    source = tmp_path / "source.pdf"
    _make_pdf(source)

    # A. Configured external projection remains ready while raw_root is present,
    #    but returns unavailable if raw_root disappears from disk.
    raw = tmp_path / "raw_ext"
    custom_proj = tmp_path / "custom" / "projection.sqlite"
    build_bundle(source, raw, {"cnki_id": "CDFD:1024839201.nh", "paper_id": 1}, resource_index_path=custom_proj)
    ridx.sync_resource_projection(raw, projection_path=custom_proj)
    assert ridx.projection_status(raw, projection_path=custom_proj)["state"] == "ready"

    shutil.rmtree(raw)
    assert ridx.projection_status(raw, projection_path=custom_proj)["state"] == "unavailable"
    cnki_catalog.resources = cnki_resources.LocalBundleProvider(raw, projection_path=custom_proj)
    cnki_catalog.config.update({"raw_root": str(raw), "resource_index_path": str(custom_proj)})
    with TestClient(Starlette(routes=cnki.routes(cnki_catalog))) as client:
        resp = client.get("/api/cnki/papers?has_fulltext=1")
        assert resp.status_code == 503
        assert resp.json() == {"error": "resource_projection_unavailable"}

    # B. When raw_root/papers vanishes while projection still records rows or dir_mtimes,
    #    projection_status must return stale rather than skipping checks and reporting ready.
    raw2 = tmp_path / "raw_local"
    build_bundle(source, raw2, {"cnki_id": "CDFD:1024839201.nh", "paper_id": 1})
    ridx.sync_resource_projection(raw2)
    assert ridx.projection_status(raw2)["state"] == "ready"

    shutil.rmtree(raw2 / "papers")
    assert ridx.projection_status(raw2)["state"] == "stale"

    # Even with total_bundles == 0, non-empty historical dir_mtimes + vanished papers/ must stay stale.
    raw3 = tmp_path / "raw_empty_papers"
    (raw3 / "papers" / "CDFD").mkdir(parents=True)
    ridx.sync_resource_projection(raw3)
    assert ridx.projection_status(raw3)["state"] == "ready"
    shutil.rmtree(raw3 / "papers")
    status_after_vanish = ridx.projection_status(raw3)
    assert status_after_vanish["total_bundles"] == 0
    assert status_after_vanish["state"] == "stale"


def test_projection_status_ignores_stale_meta_counts_after_interrupted_batch_sync(tmp_path, monkeypatch):
    source = tmp_path / "sample.pdf"
    _make_pdf(source)
    raw = tmp_path / "raw_interrupted"
    build_bundle(source, raw, {"cnki_id": "CDFD:1024839301.nh", "paper_id": 1})
    ridx.sync_resource_projection(raw)
    assert ridx.projection_status(raw)["total_bundles"] == 1

    build_bundle(source, raw, {"cnki_id": "CDFD:1024839302.nh", "paper_id": 2})
    build_bundle(source, raw, {"cnki_id": "CDFD:1024839303.nh", "paper_id": 3})
    monkeypatch.setattr(ridx, "SYNC_BATCH_SIZE", 1)
    real_inspect = ridx._inspect_bundle
    calls = {"n": 0}

    def fail_on_third(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("simulated_mid_sync_crash")
        return real_inspect(*args, **kwargs)

    monkeypatch.setattr(ridx, "_inspect_bundle", fail_on_third)
    with pytest.raises(RuntimeError, match="simulated_mid_sync_crash"):
        ridx.sync_resource_projection(raw, force=True)

    st = ridx.projection_status(raw)
    assert st["state"] == "stale"
    assert st["total_bundles"] == 3
    assert st["ready_bundles"] == 3

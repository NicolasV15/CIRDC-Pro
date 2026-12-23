"""Explicit local CLI. Catalogs/indexes are opened read-only; no collection."""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
from contextlib import closing
from pathlib import Path

from ..cnki_resources import ResourceError
from .builder import build_bundle
from .converter import ConversionError, ConverterConfig, doctor
from .inspector import ProbeError
from .mineru import MinerUError


def _normal(value):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value or "")).casefold()


def _doi_key(value):
    value = (value or "").strip().casefold().removeprefix("https://doi.org/")
    match = re.search(r"d\.cnki\.[a-z0-9]+\.\d{4}\.[a-z0-9]+", value)
    return match[0] if match else value


def match_paper(records, source, *, cnki_id=None, filename=None, doi=None, title=None):
    records = list(records)
    basename, stem = Path(source).name, Path(source).stem
    if cnki_id:
        matches = [p for p in records if p.get("cnki_id") == cnki_id]
    elif doi:
        matches = [p for p in records if _doi_key(p.get("doi")) == _doi_key(doi)]
    elif title:
        matches = [p for p in records if _normal(p.get("title")) == _normal(title)]
    elif filename:
        matches = [p for p in records if filename.casefold() in {
            str(p.get("kns_filename") or p.get("filename") or "").casefold(),
            str(p.get("cnki_id", "")).partition(":")[2].casefold()}]
    else:
        matches = []
        for paper in records:
            names = [paper.get("kns_filename") or paper.get("filename") or "", paper.get("cnki_id", "").partition(":")[2]]
            name_match = any(n and (n.casefold() == basename.casefold() or Path(n).stem.casefold() == stem.casefold()) for n in names)
            doi_match = bool(paper.get("doi") and _doi_key(paper["doi"]) in basename.casefold())
            title_match = bool(paper.get("title") and _normal(paper["title"]) == _normal(stem.split("_")[0]))
            if name_match or doi_match or title_match:
                matches.append(paper)
    if len(matches) != 1:
        raise ValueError("paper_not_found" if not matches else "ambiguous_paper_match")
    return matches[0]


def load_catalog(path):
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    records = value if isinstance(value, list) else value.get("records", value.get("papers")) if isinstance(value, dict) else None
    if not isinstance(records, list) or not all(isinstance(v, dict) and v.get("cnki_id") for v in records):
        raise ValueError("invalid_catalog_records")
    return records


def load_index(path, database_id, *, cnki_id=None, paper_id=None):
    if not database_id:
        raise ValueError("database_id_required")
    with closing(sqlite3.connect(Path(path).resolve(strict=True).as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        if [r[0] for r in db.execute("SELECT database_id FROM identity")] != [database_id]:
            raise ValueError("cnki_index_identity_mismatch")
        deadline = time.monotonic() + 8
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 20000)
        columns = {row[1] for row in db.execute("PRAGMA table_info(documents)")}
        if paper_id is not None:
            rows = db.execute("SELECT id,document FROM documents WHERE deleted=0 AND id=? LIMIT 1", (paper_id,))
        elif cnki_id and "cnki_id" in columns:
            rows = db.execute("SELECT id,document FROM documents WHERE deleted=0 AND cnki_id=?", (cnki_id,))
        else:
            rows = db.execute("SELECT id,document FROM documents WHERE deleted=0")
        return [dict(json.loads(row[1]), paper_id=row[0]) for row in rows]


def main(argv=None):
    from ...compat import env_get
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=env_get("SIFTRA_CNKI_BUNDLE_CONFIG", "CIRDC_CNKI_BUNDLE_CONFIG"))
    subs = parser.add_subparsers(dest="command", required=True)
    check = subs.add_parser("doctor", help="Check tool, pinned version, fonts and PDF support")
    ingest = subs.add_parser("ingest-file", help="Build a reading bundle and Stage-4 patch")
    sync_res = subs.add_parser("sync-resources", help="Build or refresh the CNKI resource availability projection")
    for sub in (check, ingest, sync_res):
        sub.add_argument("--config", default=argparse.SUPPRESS)
    sync_res.add_argument("--raw-root", type=Path)
    sync_res.add_argument("--resource-index-path", type=Path)
    sync_res.add_argument("--force", action="store_true")
    ingest.add_argument("source", type=Path)
    ingest.add_argument("--raw-root", type=Path)
    ingest.add_argument("--resource-index-path", type=Path)
    catalog = ingest.add_mutually_exclusive_group()
    catalog.add_argument("--catalog", type=Path)
    catalog.add_argument("--index-path", type=Path)
    ingest.add_argument("--database-id")
    ingest.add_argument("--cnki-id")
    ingest.add_argument("--paper-id", type=int)
    ingest.add_argument("--filename")
    ingest.add_argument("--doi")
    ingest.add_argument("--title")
    mineru = ingest.add_mutually_exclusive_group()
    mineru.add_argument("--mineru-output", type=Path)
    mineru.add_argument("--no-mineru", action="store_true")
    args = parser.parse_args(argv)
    try:
        config = json.loads(Path(args.config).expanduser().read_text(encoding="utf-8")) if args.config else {}
        converter = ConverterConfig.from_dict(config)
        if args.command == "doctor":
            result = doctor(converter)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result["ready"] else 1
        if args.command == "sync-resources":
            from ..cnki_resource_index import sync_resource_projection
            root = args.raw_root or config.get("raw_root")
            if not root:
                raise ValueError("raw_root_required")
            proj_path = args.resource_index_path or config.get("resource_index_path")
            result = sync_resource_projection(root, projection_path=proj_path, force=args.force)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        root = args.raw_root or config.get("raw_root")
        if not root:
            raise ValueError("raw_root_required")
        if args.catalog:
            records = load_catalog(args.catalog)
        elif args.index_path:
            records = load_index(
                args.index_path, args.database_id or config.get("database_id"),
                cnki_id=args.cnki_id, paper_id=args.paper_id,
            )
        elif config.get("catalog_path"):
            records = load_catalog(config["catalog_path"])
        elif config.get("index_path"):
            records = load_index(
                config["index_path"], args.database_id or config.get("database_id"),
                cnki_id=args.cnki_id, paper_id=args.paper_id,
            )
        elif args.cnki_id and not any((args.filename, args.doi, args.title)):
            records = [{"cnki_id": args.cnki_id}]
        else:
            raise ValueError("catalog_or_explicit_identity_required")
        paper = match_paper(records, args.source, cnki_id=args.cnki_id, filename=args.filename, doi=args.doi, title=args.title)
        if args.paper_id is not None:
            if paper.get("paper_id", paper.get("id", args.paper_id)) != args.paper_id:
                raise ValueError("paper_id_mismatch")
            paper = dict(paper, paper_id=args.paper_id)
        result = build_bundle(args.source, root, paper, converter_config=converter,
                              mineru_output=args.mineru_output, fulltext_sqlite_path=config.get("fulltext_sqlite_path"),
                              resource_index_path=args.resource_index_path or config.get("resource_index_path"),
                              mineru_config=None if args.no_mineru or args.mineru_output else config.get("mineru"))
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ConversionError, ProbeError, MinerUError) as exc:
        result = {"state": "failed", "error": str(exc)}
        if hasattr(exc, "report"):
            result.update(state=exc.report["state"], source_probe=exc.report)
        print(json.dumps(result), file=sys.stderr)
        return 1
    except ResourceError as exc:
        print(json.dumps({"state": "failed", "error": exc.code}), file=sys.stderr)
        return 1
    except (ValueError, OSError, sqlite3.Error, KeyError) as exc:
        # Filenames, credentials and private endpoints may appear in exception
        # text. Only known domain codes or a generic boundary error are public.
        message = str(exc)
        code = message if re.fullmatch(r"[a-z][a-z0-9_]+", message) else "invalid_input_or_configuration"
        print(json.dumps({"state": "failed", "error": code}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

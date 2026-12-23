"""Local, explicit construction of immutable CNKI reading renderings."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .converter import convert_file, file_sha256, validate_pdf
from .extractor import extract_clean_pdf_pages, extract_pdf_page_text, extract_thesis_enrich_patch
from .inspector import MAX_INPUT, UnsupportedSource, inspect_file
from .mineru import MinerUError, fetch_output, read_output
from .rendering import render_blocks

BUNDLE_VERSION = "cnki-bundle-v2"


def safe_item_key(value):
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", value) and ".." not in value:
        return value
    return "item-" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def _json(path, value):
    path = Path(path)
    with path.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def _tree_hashes(root):
    return {p.relative_to(root).as_posix(): file_sha256(p) for p in sorted(root.rglob("*")) if p.is_file()}


def _merge_patch(base, supplement):
    sources = list(dict.fromkeys(base["enriched_sources"] + supplement["enriched_sources"]))
    for field, value in supplement.items():
        if field == "references" and len(value) > len(base.get(field, ())):
            base[field] = value
        elif field in {"keywords", "keywords_en"}:
            abstract = "abstract_en" if field == "keywords_en" else "abstract"
            if abstract not in base or base[abstract] == supplement.get(abstract):
                base.setdefault(field, value)
        else:
            base.setdefault(field, value)
    base["enriched_sources"] = sources


def _safe_existing(root, target):
    if not target.resolve().is_relative_to(root):
        raise ValueError("bundle_path_escape")
    if target.exists() and (target.is_symlink() or any(p.is_symlink() for p in target.rglob("*"))):
        raise ValueError("bundle_symlink")


def build_bundle(source, raw_root, paper, *, converter_config=None, mineru_output=None, mineru_config=None,
                 fulltext_sqlite_path=None, resource_index_path=None):
    """Publish manifest last. A failure never replaces an earlier good bundle.

    The builder produces a Stage-4 patch but never writes metadata databases.
    Its lock coordinates CLI invocations for one paper, not an HTTP worker queue.
    """
    import pymupdf as fitz
    if mineru_output is not None and mineru_config is not None:
        raise ValueError("choose_one_mineru_source")
    cnki_id = paper["cnki_id"]
    db_code, separator, item_key = cnki_id.partition(":")
    if db_code not in {"CDFD", "CMFD", "CDMD", "CNKI"} or not separator or not item_key:
        raise ValueError("invalid_cnki_identity")
    catalog_code = paper.get("db_code", db_code)
    # A fingerprint identity can survive classification into a thesis catalog.
    # The bundle path must still use the identity prefix the reader resolves.
    fallback_identity = db_code == "CNKI" and re.fullmatch(r"[a-f0-9]{20}", item_key)
    if catalog_code != db_code and not (fallback_identity and catalog_code in {"CDFD", "CMFD", "CDMD"}):
        raise ValueError("cnki_db_code_mismatch")
    paper_id = paper.get("paper_id", paper.get("id"))
    if paper_id is not None and (type(paper_id) is not int or paper_id < 1):
        raise ValueError("invalid_paper_id")
    source = Path(source).resolve(strict=True)
    if not source.is_file() or source.stat().st_size > MAX_INPUT:
        raise ValueError("input_size_limit")
    root = Path(raw_root).expanduser().resolve()
    target = root / "papers" / db_code / safe_item_key(item_key)
    _safe_existing(root, target)
    from ..cnki_resource_index import _dir_stat_snapshot, upsert_bundle_projection
    # Capture the namespace before mkdir, the lock and staging change its mtime.
    before_publish = _dir_stat_snapshot(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(target.name + ".lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _safe_existing(root, target)
        with tempfile.TemporaryDirectory(prefix=".cnki-build-", dir=target.parent) as tmp:
            stage = Path(tmp) / "bundle"
            original = stage / "original"
            original.mkdir(parents=True)
            staged_source = original / "source.bin"
            shutil.copyfile(source, staged_source)
            probe = inspect_file(staged_source)
            if probe["state"] != "supported":
                raise UnsupportedSource(probe)
            extension = {"PDF": "pdf", "HN-A": "nh", "KDH": "kdh"}.get(probe["format"], "caj")
            source_name = "source." + extension
            staged_source.rename(original / source_name)
            old = None
            if target.exists():
                old = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
                if old["cnki_id"] != cnki_id or old["source"]["sha256"] != probe["sha256"] or old.get("paper_id") != paper_id:
                    raise ValueError("bundle_identity_or_source_conflict")
                if old["source"]["path"] != "original/" + source_name:
                    raise ValueError("invalid_bundle_source_path")
                if file_sha256(target / "original" / source_name) != probe["sha256"]:
                    raise ValueError("bundle_source_corrupt")
                conversion = old["conversion"]
                validate_pdf(target / "original" / "paper.pdf", conversion["page_count"])
                if file_sha256(target / "original" / "paper.pdf") != conversion["sha256"]:
                    raise ValueError("bundle_pdf_corrupt")
                shutil.copyfile(target / "original" / "paper.pdf", original / "paper.pdf")
            else:
                conversion = convert_file(original / source_name, original / "paper.pdf", converter_config, probe=probe)
            _json(original / "source_probe.json", probe)
            pdf_path = original / "paper.pdf"
            with fitz.open(pdf_path) as pdf:
                pdf_pages = [extract_pdf_page_text(page) for page in pdf]
            parse_info, blocks, input_root = None, None, None
            if mineru_config is not None:
                max_pages = int(mineru_config.get("max_pages", 400))
                if not 1 <= max_pages <= 400 or conversion["page_count"] > max_pages:
                    raise MinerUError("mineru_page_limit")
                mineru_output = Path(tmp) / "mineru"
                parse_info = fetch_output(pdf_path, mineru_output, mineru_config)
            if mineru_output is not None:
                blocks, input_root, output_info = read_output(mineru_output)
                parse_info = dict(parse_info or {}, **output_info)
                # Assets and source geometry also affect the immutable version.
                parse_info["input_digest"] = hashlib.sha256(json.dumps(
                    _tree_hashes(input_root), sort_keys=True).encode()).hexdigest()
            provenance = conversion["converter_version"] + ":" + BUNDLE_VERSION + ":pymupdf-" + fitz.VersionBind
            provenance += ":" + parse_info["input_digest"] if parse_info else ":pdf-only"
            previous_renders = old.get("renders", {}) if old else {}
            legacy_id = hashlib.sha256((conversion["sha256"] + provenance).encode()).hexdigest()[:32]
            # Reuse existing MinerU renders byte-for-byte. New artifacts get a
            # distinct immutable ID, including when rebuilding a legacy PDF-only bundle.
            if blocks is not None and legacy_id in previous_renders:
                render_id = legacy_id
            else:
                provenance += ":vector-pages-v1"
                render_id = hashlib.sha256((conversion["sha256"] + provenance).encode()).hexdigest()[:32]
            if render_id in previous_renders:
                if _tree_hashes(target / "derived" / render_id) != previous_renders[render_id]:
                    raise ValueError("bundle_render_corrupt")
                prior_document = json.loads((target / "derived" / render_id / "document.json").read_text(encoding="utf-8"))
                manifest = dict(old, active_render_id=render_id, reading_state=prior_document["state"])
                manifest["resources"] = {"pdf": old["resources"]["pdf"],
                                         "document": {"state": prior_document["state"], "version": render_id}}
            else:
                derived = stage / "derived" / render_id
                assets_dir = derived / "assets"
                assets_dir.mkdir(parents=True)
                native_toc = probe["toc"]
                source_kind = "pdf_parse" if probe["format"] in {"PDF", "KDH"} else "cnki_caj_parse"
                state = "ready" if blocks is not None else "not_configured"
                toc, assets, body, parsed_pages = native_toc, [], "", None
                if blocks is not None:
                    def asset_url(asset_id):
                        return f"/api/cnki/papers/{paper_id}/assets/{asset_id}?version={render_id}"
                    body, toc, assets, parsed_pages = render_blocks(blocks, pdf_path, input_root, assets_dir,
                                                                   native_toc, asset_url=asset_url if paper_id else None)
                    if not body.strip() or not blocks:
                        raise MinerUError("empty_mineru_document")
                patch_args = {"toc": native_toc, "source_format": probe["format"],
                              "native_pages": probe["native_pages"], "appinfo": probe.get("appinfo"),
                              "cnki_id": cnki_id, "paper_id": paper_id}
                patch = extract_thesis_enrich_patch(pdf_pages, **patch_args)
                if parsed_pages is not None:
                    # Keep complete vector fields and fill gaps from the parser.
                    parsed_patch = extract_thesis_enrich_patch(parsed_pages, **patch_args)
                    _merge_patch(patch, parsed_patch)
                if blocks and parse_info.get("page_mapping") == "unavailable":
                    # Markdown has no physical-page map; never apply TOC page
                    # offsets to it. PDF/native extraction still runs above.
                    from .extractor import _html_text
                    _merge_patch(patch, extract_thesis_enrich_patch(text=_html_text(body), cnki_id=cnki_id, paper_id=paper_id))
                document = {"state": state, "version": render_id, "source": source_kind, "toc": toc,
                            "assets_total": len(assets), "assets_ready": len(assets), "assets": assets,
                            "fetched_at": datetime.now(timezone.utc).isoformat(), "parser": parse_info,
                            "body_path": "content.html", "converter_version": provenance}
                fields = sorted(set(patch) - {"cnki_id", "paper_id", "enriched_sources"})
                document["extraction"] = {"state": "ready" if fields else "missing_text", "fields": fields}
                if paper_id:
                    document["body_url"] = f"/api/cnki/papers/{paper_id}/body?version={render_id}"
                (derived / "content.html").write_text(body, encoding="utf-8")
                _json(derived / "document.json", document)
                _json(derived / "enrich_patch.json", patch)
                _json(derived / "pdf_pages.json", extract_clean_pdf_pages(
                    pdf_pages, toc=native_toc, native_pages=probe["native_pages"], source_format=probe["format"]))
                renders = dict(previous_renders, **{render_id: _tree_hashes(derived)})
                manifest = {"schema_version": 1, "cnki_id": cnki_id, "paper_id": paper_id, "db_code": db_code,
                            "item_key": safe_item_key(item_key), "source_format": probe["format"],
                            "source": {"path": "original/" + source_name, "sha256": probe["sha256"],
                                       "size_bytes": probe["size_bytes"]},
                            "page_count": conversion["page_count"], "toc_count": len(native_toc),
                            "conversion": conversion, "active_render_id": render_id, "renders": renders,
                            "reading_state": state, "resources": {"pdf": {"state": "ready", "path": "original/paper.pdf"},
                            "document": {"state": state, "version": render_id}}}
            _json(stage / "manifest.json", manifest)
            if not target.exists():
                os.replace(stage, target)
            else:
                render_target = target / "derived" / render_id
                if not render_target.exists():
                    os.replace(stage / "derived" / render_id, render_target)
                os.replace(stage / "manifest.json", target / "manifest.json")
        upsert_bundle_projection(root, target, manifest, projection_path=resource_index_path,
                                 publication=(before_publish, db_code, old is None))
        if fulltext_sqlite_path and paper_id is not None:
            from ..cnki_fulltext import index_bundle
            index_bundle(fulltext_sqlite_path, target, paper_id=paper_id)
    return {"bundle": str(target), "manifest": manifest,
            "enrich_patch": str(target / "derived" / render_id / "enrich_patch.json")}

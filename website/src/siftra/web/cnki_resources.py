"""SELECT-only local bundle provider. No acquisition or conversion dependencies."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import time
import unicodedata
import zipfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

from lxml import etree
from lxml import html as markup
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from .pdf_files import pdf_file_stat
from .settings import state_dir

VERSION = re.compile(r"[a-f0-9]{32}\Z")
ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}\.(?:png|jpg|jpeg|webp)\Z", re.IGNORECASE)
BASE_HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
                "X-Frame-Options": "SAMEORIGIN", "Cache-Control": "private, no-store",
                "Content-Security-Policy": "default-src 'none'; img-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'"}
IMMUTABLE = "private, max-age=31536000, immutable"
ARCHIVE_PATH = "/api/resources/cnki/archives"
ARCHIVE_TTL_SECONDS = 3600
ARCHIVE_BODY_LIMIT = 65536
ARCHIVE_LIMIT = 64
ARCHIVES_PER_PEER = 8
ARCHIVE_ITEM_LIMIT = 100
ARCHIVE_TOKEN = re.compile(r"[0-9a-f]{32}")
ARCHIVE_FILE = re.compile(r"([0-9a-f]{32})\.zip|\.prepare-([0-9a-f]{32})\.zip\.part")
UNSAFE_FILENAME = re.compile(r'[/\\:*?"<>|\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]')
DEVICE_FILENAME = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.IGNORECASE)
PDF_CHUNK_SIZE = 1024 * 1024


class ResourceError(RuntimeError):
    def __init__(self, code, status=503):
        self.code, self.status = code, status
        super().__init__(code)


def _safe_key(value):
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", value) and ".." not in value:
        return value
    return "item-" + hashlib.sha256(value.encode()).hexdigest()[:32]


class LocalBundleProvider:
    """Read-only provider protocol: summary, ready_ids, document, body, asset, pdf.

    Provider instances can be injected at route construction by a future
    siftra.web_resources plugin. GETs never discover or load plugins themselves.
    """
    identifier = "cnki-local"

    def __init__(self, raw_root=None, *, projection_path=None):
        self.root = Path(raw_root).expanduser().resolve() if raw_root else None
        self.projection_path = (
            Path(projection_path).expanduser().resolve()
            if projection_path
            else (self.root / "cnki-resources.sqlite" if self.root else None)
        )
        self._validated_pdfs = {}

    def projection_status(self):
        from .cnki_resource_index import projection_status
        return projection_status(self.root, projection_path=self.projection_path)

    @contextmanager
    def projection_uri(self):
        from .cnki_resource_index import snapshot_uri
        if self.projection_path is None or self.projection_path.is_symlink() or not self.projection_path.is_file():
            yield None
            return
        with snapshot_uri(self.projection_path) as uri:
            yield uri

    def projected_summaries(self, papers):
        from .cnki_resource_index import query_projected_summaries, summary_from_projection_row
        paper_list = list(papers)
        status = self.projection_status()
        state = status["state"]
        if state == "not_configured":
            return {
                p["cnki_id"]: summary_from_projection_row(str(p["paper_id"]), None, absent="not_configured")
                for p in paper_list if p.get("cnki_id")
            }
        if state == "missing" and status.get("empty_library"):
            return {
                p["cnki_id"]: summary_from_projection_row(str(p["paper_id"]), None, absent="missing")
                for p in paper_list if p.get("cnki_id")
            }
        if state in ("ready", "stale") and self.projection_path is not None:
            return query_projected_summaries(self.projection_path, paper_list, absent="missing")
        return None

    def projected_ready_ids(self):
        from .cnki_resource_index import query_projected_ready_ids
        if self.projection_path is None or self.projection_path.is_symlink() or not self.projection_path.is_file():
            return []
        return query_projected_ready_ids(self.projection_path)

    @contextmanager
    def _open(self, relative):
        parts = Path(relative).parts
        if not self.root or not parts or Path(relative).is_absolute() or any(p in {".", "..", ""} or "\\" in p for p in parts):
            raise ResourceError("invalid_resource_path", 404)
        descriptors = []
        try:
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            descriptors.append(directory)
            for part in parts[:-1]:
                directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                descriptors.append(directory)
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ResourceError("invalid_resource_file", 404)
                yield stream
        finally:
            for fd in reversed(descriptors):
                os.close(fd)

    def _bytes(self, relative, limit):
        with self._open(relative) as stream:
            if os.fstat(stream.fileno()).st_size > limit:
                raise ResourceError("resource_size_limit")
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise ResourceError("resource_size_limit")
            return data

    def _json(self, relative, limit=4 * 1024**2):
        try:
            value = json.loads(self._bytes(relative, limit))
        except (ValueError, UnicodeError) as exc:
            raise ResourceError("invalid_bundle_json") from exc
        if not isinstance(value, dict):
            raise ResourceError("invalid_bundle_json")
        return value

    def _bundle(self, paper):
        db_code, sep, key = paper["cnki_id"].partition(":")
        if not sep or not key or db_code not in {"CDFD", "CMFD", "CDMD", "CNKI"}:
            raise ResourceError("invalid_bundle_identity")
        prefix = Path("papers") / db_code / _safe_key(key)
        if self.root is None:
            return prefix, None
        try:
            manifest = self._json(prefix / "manifest.json")
        except FileNotFoundError:
            return prefix, None
        if (manifest.get("schema_version") != 1 or manifest.get("cnki_id") != paper["cnki_id"] or
                manifest.get("db_code") != db_code or manifest.get("item_key") != _safe_key(key) or
                manifest.get("paper_id") is not None and str(manifest["paper_id"]) != str(paper["paper_id"])):
            raise ResourceError("bundle_identity_mismatch", 409)
        if not isinstance(manifest.get("renders"), dict):
            raise ResourceError("invalid_bundle_manifest")
        return prefix, manifest

    def _render(self, prefix, manifest, version=None):
        selected = version if version is not None else manifest.get("active_render_id")
        if not isinstance(selected, str) or not VERSION.fullmatch(selected):
            raise ResourceError("invalid_document_version", 422 if version is not None else 503)
        hashes = manifest["renders"].get(selected)
        if not isinstance(hashes, dict):
            raise ResourceError("document_version_not_found", 404)
        directory = prefix / "derived" / selected
        data = self._bytes(directory / "document.json", 4 * 1024**2)
        self._digest(data, hashes.get("document.json"))
        try:
            doc = json.loads(data)
        except (ValueError, UnicodeError) as exc:
            raise ResourceError("invalid_document_json") from exc
        if (not isinstance(doc, dict) or doc.get("version") != selected or
                doc.get("state") not in {"ready", "not_configured", "failed", "missing"} or
                doc.get("source") not in {"cnki_caj_parse", "cnki_pdf_parse", "pdf_parse"}):
            raise ResourceError("invalid_document_metadata")
        return directory, selected, hashes, doc

    @staticmethod
    def _digest(data, expected):
        if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected) or hashlib.sha256(data).hexdigest() != expected:
            raise ResourceError("resource_digest_mismatch", 409)

    def _pdf_stream(self, prefix, manifest, *, verify_hash):
        path = prefix / "original" / "paper.pdf"
        # The fd walk rejects symlinks; pdf_file_stat remains the shared signature
        # boundary. Comparing inode/stat binds its result to the opened stream.
        cm = self._open(path)
        stream = cm.__enter__()
        try:
            checked = pdf_file_stat(self.root / path, signature=True)
            actual = os.fstat(stream.fileno())
            identity = (actual.st_dev, actual.st_ino, actual.st_mtime_ns, actual.st_ctime_ns, actual.st_size)
            if identity != (checked.st_dev, checked.st_ino, checked.st_mtime_ns, checked.st_ctime_ns, checked.st_size):
                raise ResourceError("resource_changed", 409)
            expected = manifest.get("conversion", {}).get("sha256")
            cache_key = (str(path), identity, expected)
            if verify_hash and cache_key not in self._validated_pdfs:
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024**2), b""):
                    digest.update(chunk)
                if digest.hexdigest() != expected:
                    raise ResourceError("pdf_digest_mismatch", 409)
                if len(self._validated_pdfs) > 256:
                    self._validated_pdfs.clear()
                self._validated_pdfs[cache_key] = True
            stream.seek(0)
            return cm, stream, actual
        except ValueError as exc:
            cm.__exit__(None, None, None)
            raise ResourceError("invalid_pdf_signature") from exc
        except BaseException:
            cm.__exit__(None, None, None)
            raise

    def summary(self, paper):
        prefix, manifest = self._bundle(paper)
        absent = "not_configured" if self.root is None else "missing"
        out = {"state": absent, "reading_ready": False, "source_format": None, "toc_count": 0,
               "resources": {"caj": {"state": absent}, "pdf": {"state": absent}, "document": {"state": absent, "version": None}}}
        if manifest is None:
            return out
        base = "/api/cnki/papers/" + str(paper["paper_id"])
        out.update(source_format=manifest.get("source_format"), toc_count=manifest.get("toc_count", 0))
        pdf_declared = manifest.get("resources", {}).get("pdf", {}).get("state", "missing")
        out["resources"]["pdf"]["state"] = pdf_declared
        if pdf_declared == "ready":
            try:
                cm, _, _ = self._pdf_stream(prefix, manifest, verify_hash=False)
                cm.__exit__(None, None, None)
            except FileNotFoundError:
                out["resources"]["pdf"]["state"] = "missing"
            else:
                out["resources"]["pdf"].update(
                    download_url=base + "/files/pdf?download=1", reader_url=base + "/pdf/reader",
                    resource_url=f"/api/resources/cnki/papers/{paper['paper_id']}/pdf",
                    archive_prepare_url=ARCHIVE_PATH,
                )
        if manifest.get("source_format") in {"CAJ", "C8", "HN-A", "HN-B", "KDH"}:
            source = manifest.get("source", {}).get("path", "")
            if not re.fullmatch(r"original/source\.(?:caj|nh|kdh)", source):
                raise ResourceError("invalid_source_path")
            try:
                with self._open(prefix / source):
                    pass
                out["resources"]["caj"]["state"] = "ready"
            except FileNotFoundError:
                out["resources"]["caj"]["state"] = "missing"
        if manifest.get("active_render_id"):
            directory, version, hashes, doc = self._render(prefix, manifest)
            state = doc["state"]
            if state == "ready":
                # A descriptor alone must never claim an absent body is ready.
                with self._open(directory / "content.html") as body:
                    if os.fstat(body.fileno()).st_size == 0 or "content.html" not in hashes:
                        raise ResourceError("missing_document_body")
            out["resources"]["document"] = {"state": state, "version": version}
            out["reading_ready"] = state == "ready"
        out["state"] = "ready" if out["reading_ready"] or out["resources"]["pdf"]["state"] == "ready" else "missing"
        return out

    def ready_ids(self):
        if self.root is None or not self.root.exists():
            return []
        ready, visited, deadline = [], 0, time.monotonic() + 8
        papers = self.root / "papers"
        if not papers.exists():
            return ready
        if papers.is_symlink():
            raise ResourceError("unsafe_bundle_directory")
        for db_code in ("CDFD", "CMFD", "CDMD", "CNKI"):
            directory = papers / db_code
            if not directory.exists():
                continue
            if directory.is_symlink():
                raise ResourceError("unsafe_bundle_directory")
            for path in directory.iterdir():
                visited += 1
                if visited > 10000 or time.monotonic() > deadline:
                    raise ResourceError("bundle_listing_limit")
                if path.name.endswith(".lock") or path.name.startswith(".cnki-build-"):
                    continue
                if path.is_symlink() or not path.is_dir():
                    raise ResourceError("unsafe_bundle_directory")
                manifest = self._json(path.relative_to(self.root) / "manifest.json")
                paper = {"cnki_id": manifest.get("cnki_id", ""), "paper_id": manifest.get("paper_id")}
                if self.summary(paper)["state"] == "ready":
                    ready.append(paper["cnki_id"])
                if len(ready) > 10000:
                    raise ResourceError("bundle_listing_limit")
        return sorted(set(ready))

    def document(self, paper, version=None):
        prefix, manifest = self._bundle(paper)
        if manifest is None:
            return {"state": "not_configured" if self.root is None else "missing", "document": None}
        directory, selected, hashes, doc = self._render(prefix, manifest, version)
        if doc["state"] != "ready":
            return {"state": doc["state"], "document": None}
        with self._open(directory / "content.html") as body:
            if os.fstat(body.fileno()).st_size == 0 or "content.html" not in hashes:
                raise ResourceError("missing_document_body")
        base = "/api/cnki/papers/" + str(paper["paper_id"])
        public = {k: doc.get(k) for k in ("version", "source", "toc", "assets_total", "assets_ready", "fetched_at")}
        public["toc"] = [{k: v for k, v in entry.items() if k in {"id", "title", "level", "page"}} for entry in doc.get("toc", [])]
        public["body_url"] = base + "/body?version=" + selected
        return {"state": "ready", "document": public}

    def pdf_pages(self, paper, version=None):
        prefix, manifest = self._bundle(paper)
        if manifest is None:
            return None
        directory, selected, hashes, doc = self._render(prefix, manifest, version)
        from .cnki_bundle.extractor import PUA, extract_clean_pdf_pages, extract_pdf_page_text

        if "pdf_pages.json" in hashes:
            data = self._bytes(directory / "pdf_pages.json", 32 * 1024**2)
            self._digest(data, hashes["pdf_pages.json"])
            try:
                parsed = json.loads(data)
                if (not isinstance(parsed, dict) or parsed.get("schema_version") != 1
                        or not isinstance(parsed.get("pages"), list)):
                    raise ValueError("invalid_pages")
                pages = parsed["pages"]
                for entry in pages:
                    if (not isinstance(entry, dict) or type(entry.get("page")) is not int or entry["page"] < 1
                            or entry.get("section") is not None and not isinstance(entry["section"], str)
                            or not isinstance(entry.get("text"), str) or not entry["text"].strip()
                            or PUA.search(entry["text"])):
                        raise ValueError("invalid_page")
            except (ValueError, RecursionError) as exc:
                raise ResourceError("invalid_pdf_pages") from exc
        elif manifest.get("resources", {}).get("pdf", {}).get("state") == "ready":
            try:
                import pymupdf as fitz
            except ImportError as exc:
                raise ResourceError("cnki_pdf_text_unavailable") from exc
            cm, stream, _ = self._pdf_stream(prefix, manifest, verify_hash=True)
            try:
                with fitz.open(stream=stream.read(), filetype="pdf") as pdf:
                    pages = extract_clean_pdf_pages(
                        (extract_pdf_page_text(page) for page in pdf), toc=doc.get("toc", ()))["pages"]
            finally:
                cm.__exit__(None, None, None)
        else:
            return None
        return {"version": selected, "toc": doc.get("toc", []), "pages": pages} if pages else None

    def _ready_render(self, paper, version):
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            raise ResourceError("invalid_document_version", 422)
        prefix, manifest = self._bundle(paper)
        if manifest is None:
            raise ResourceError("resource_not_found", 404)
        directory, selected, hashes, doc = self._render(prefix, manifest, version)
        if doc["state"] != "ready":
            raise ResourceError("document_not_ready", 404)
        return directory, selected, hashes, doc

    def body(self, paper, version):
        directory, selected, hashes, doc = self._ready_render(paper, version)
        data = self._bytes(directory / "content.html", 32 * 1024**2)
        self._digest(data, hashes.get("content.html"))
        return _clean_body(data.decode("utf-8"), paper["paper_id"], selected, doc)

    def asset(self, paper, version, asset_id):
        if not ASSET.fullmatch(asset_id):
            raise ResourceError("invalid_asset_id", 404)
        directory, _, hashes, doc = self._ready_render(paper, version)
        if not any(a.get("id") == asset_id and a.get("state") == "ready" for a in doc.get("assets", [])):
            raise ResourceError("asset_not_found", 404)
        data = self._bytes(directory / "assets" / asset_id, 64 * 1024**2)
        self._digest(data, hashes.get("assets/" + asset_id))
        kind = "image/png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg" if data.startswith(b"\xff\xd8\xff") else "image/webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None
        if not kind or kind != {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}[asset_id.rsplit(".", 1)[1].lower()]:
            raise ResourceError("invalid_asset_signature")
        return data, kind

    def pdf(self, paper):
        prefix, manifest = self._bundle(paper)
        if manifest is None or manifest.get("resources", {}).get("pdf", {}).get("state") != "ready":
            raise ResourceError("pdf_not_found", 404)
        return self._pdf_stream(prefix, manifest, verify_hash=True)


def _clean_body(value, paper_id, version, doc):
    root = markup.fragment_fromstring(value, create_parent="article")
    allowed = {"article", "section", "div", "p", "br", "h1", "h2", "h3", "h4", "h5", "h6", "a", "span", "sup", "sub",
               "b", "i", "em", "strong", "ul", "ol", "li", "blockquote", "pre", "code", "table", "thead", "tbody", "tfoot",
               "tr", "th", "td", "figure", "figcaption", "img", "hr"}
    assets = {a["id"] for a in doc.get("assets", []) if ASSET.fullmatch(a.get("id", "")) and a.get("state") == "ready"}
    for node in list(root.iterdescendants()):
        if not isinstance(node.tag, str):
            if node.getparent() is not None:
                node.getparent().remove(node)
            continue
        if node.tag not in allowed:
            node.drop_tree()
            continue
        attrs = {}
        for key, val in node.attrib.items():
            if key == "id" and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,127}", val):
                attrs[key] = val
            elif key == "class":
                attrs[key] = " ".join(v for v in val.split() if re.fullmatch(r"(?:doc|cnki)-[a-z0-9_-]+", v))
            elif key in {"data-page", "data-citation-order", "colspan", "rowspan"} and re.fullmatch(r"[0-9]{1,6}", val) or key == "data-copy-tex" and node.tag == "span" and len(val) <= 100000 or key == "href" and node.tag == "a" and re.fullmatch(r"#[A-Za-z][A-Za-z0-9_-]{0,127}", val) or key == "alt" and node.tag == "img":
                attrs[key] = val
        if node.tag == "img":
            asset_id = node.get("data-asset-id") or Path(node.get("src", "")).name
            if asset_id not in assets:
                node.drop_tree()
                continue
            attrs.update({"data-asset-id": asset_id, "src": f"/api/cnki/papers/{paper_id}/assets/{quote(asset_id)}?version={version}"})
        node.attrib.clear()
        node.attrib.update(attrs)
    return etree.tostring(root, method="html", encoding="unicode").encode("utf-8")


def _archive_filename(value):
    if not isinstance(value, str):
        raise ResourceError("invalid_archive_filename", 422)
    name = unicodedata.normalize("NFC", value)
    try:
        if (len(name) > 4 and name.lower().endswith(".pdf") and len(name.encode("utf-8")) <= 240
                and name == name.strip() and not name.startswith(".") and not name[:-4].endswith((".", " "))
                and not UNSAFE_FILENAME.search(name) and not DEVICE_FILENAME.match(name)):
            return name
    except UnicodeError:
        pass
    raise ResourceError("invalid_archive_filename", 422)


def _archive_items(value):
    invalid = "invalid_archive_request"
    if not isinstance(value, dict) or value.keys() not in ({"items"}, {"paper_ids"}):
        raise ResourceError(invalid, 422)
    entries = next(iter(value.values()))
    if not isinstance(entries, list) or not entries:
        raise ResourceError(invalid, 422)
    if len(entries) > ARCHIVE_ITEM_LIMIT:
        raise ResourceError("too_many_archive_items", 422)
    ids, names, items = set(), set(), []
    for entry in entries:
        if isinstance(entry, dict):
            id_keys = entry.keys() & {"number", "paper_id"}
            if len(id_keys) != 1 or entry.keys() - {"number", "paper_id", "filename"}:
                raise ResourceError(invalid, 422)
            number = entry[next(iter(id_keys))]
        else:
            number = entry
        if type(number) not in (int, str):
            raise ResourceError(invalid, 422)
        raw_number = str(number)
        clean_id = raw_number.removeprefix("cnki:")
        if not re.fullmatch(r"[1-9][0-9]{0,18}", clean_id) or clean_id in ids:
            raise ResourceError(invalid, 422)
        name = (_archive_filename(entry["filename"]) if isinstance(entry, dict) and "filename" in entry
                else f"cnki-{clean_id}.pdf")
        folded = name.casefold()
        if folded in names:
            raise ResourceError("duplicate_archive_filename", 422)
        ids.add(clean_id)
        names.add(folded)
        items.append((raw_number, int(clean_id), name))
    return items


@contextmanager
def _archive_lock(directory):
    # The directory lock coordinates reservations and expiry across reader processes.
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _clean_archives(directory):
    cutoff = time.time() - ARCHIVE_TTL_SECONDS
    active = {}
    for path in directory.iterdir():
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if info.st_mtime < cutoff:
            path.unlink()
            continue
        match = ARCHIVE_FILE.fullmatch(path.name)
        if match and stat.S_ISREG(info.st_mode):
            active[match[1] or match[2]] = info
    return active


def _archive_pdf(provider, paper):
    """Open a verified PDF positioned at byte zero, or return a per-paper skip code."""
    cm = None
    try:
        cm, stream, info = provider.pdf(paper)
        if stream.read(5) != b"%PDF-":
            raise ValueError("invalid_pdf_signature")
        stream.seek(0)
        return cm, stream, info
    except FileNotFoundError:
        code = "file_missing"
    except ResourceError as exc:
        code = "file_missing" if exc.code == "pdf_not_found" else "file_unavailable"
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        code = "file_unavailable"
    if cm is not None:
        cm.__exit__(None, None, None)
    return code


def _check_archive_item(catalog, provider, paper_id, *, prefetched=None):
    if prefetched is not None:
        paper = prefetched.get(str(paper_id))
    else:
        try:
            paper = catalog.resource_paper(paper_id)
        except OverflowError:
            # Local preview uses SQLite signed ids. Larger valid ids can exist in MySQL.
            return "not_available"
    if paper is None:
        return "not_available"
    try:
        _, manifest = provider._bundle(paper)
        if manifest is None or manifest.get("resources", {}).get("pdf", {}).get("state") != "ready":
            return "not_available"
    except (ResourceError, OSError, ValueError, TypeError, AttributeError, KeyError):
        return "file_unavailable"
    opened = _archive_pdf(provider, paper)
    if isinstance(opened, str):
        return opened
    opened[0].__exit__(None, None, None)
    return paper


def _write_archive(path, catalog, provider, items):
    ready, skipped, files = [], [], []
    prefetched = None
    if len(items) > 1 and callable(getattr(catalog, "papers_by_ids", None)):
        try:
            prefetched = catalog.papers_by_ids([str(paper_id) for _, paper_id, _ in items])
        except OverflowError:
            prefetched = None
    for number, paper_id, name in items:
        paper = _check_archive_item(catalog, provider, paper_id, prefetched=prefetched)
        if isinstance(paper, str):
            skipped.append({"number": number, "code": paper})
        else:
            ready.append((number, paper, name))
    if not ready:
        return files, skipped
    with path.open("r+b") as target, zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        for number, paper, name in ready:
            opened = _archive_pdf(provider, paper)
            if isinstance(opened, str):
                skipped.append({"number": number, "code": opened})
                continue
            cm, stream, info = opened
            try:
                chunk = stream.read(PDF_CHUNK_SIZE)
                if not chunk.startswith(b"%PDF-"):
                    skipped.append({"number": number, "code": "file_unavailable"})
                    continue
                size = 0
                with archive.open(name, "w", force_zip64=True) as output:
                    while chunk:
                        size += len(chunk)
                        if size > info.st_size:
                            raise ResourceError("archive_stale", 409)
                        output.write(chunk)
                        chunk = stream.read(PDF_CHUNK_SIZE)
                after = os.fstat(stream.fileno())
                if (size, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                        info.st_size, info.st_size, info.st_mtime_ns, info.st_ctime_ns):
                    raise ResourceError("archive_stale", 409)
                files.append({"number": number, "filename": name, "bytes": size})
            finally:
                cm.__exit__(None, None, None)
        if files:
            archive.writestr("_download_report.json", json.dumps({"files": files, "skipped": skipped}, ensure_ascii=False))
    return files, skipped


def _prepare_archive(catalog, provider, items, peer):
    directory = state_dir() / "cnki-archives"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = secrets.token_hex(16)
    temporary = directory / f".prepare-{token}.zip.part"
    owner = directory / f".owner-{token}"
    peer_key = hashlib.sha256(peer.encode()).hexdigest()
    href = None
    with _archive_lock(directory):
        active = _clean_archives(directory)
        if len(active) >= ARCHIVE_LIMIT:
            raise ResourceError("too_many_archives", 429)
        peers = sum(path.read_text() == peer_key for key in active
                    if (path := directory / f".owner-{key}").is_file())
        if peers >= ARCHIVES_PER_PEER:
            raise ResourceError("too_many_archives", 429)
        temporary.touch(mode=0o600, exist_ok=False)
        try:
            owner.write_text(peer_key)
            owner.chmod(0o600)
        except OSError:
            temporary.unlink(missing_ok=True)
            owner.unlink(missing_ok=True)
            raise
    try:
        files, skipped = _write_archive(temporary, catalog, provider, items)
        if files:
            with _archive_lock(directory):
                # Both files still belong to this reservation, including after TTL cleanup.
                os.utime(owner)
                os.utime(temporary)
                os.replace(temporary, directory / f"{token}.zip")
                href = f"{ARCHIVE_PATH}/{token}"
    finally:
        with _archive_lock(directory):
            temporary.unlink(missing_ok=True)
            if href is None:
                owner.unlink(missing_ok=True)
    return {"ready": len(files), "ready_count": len(files), "total_bytes": sum(f["bytes"] for f in files),
            "download_href": href, "archive_url": href, "skipped": skipped}


def _download_archive(token):
    directory = state_dir() / "cnki-archives"
    if directory.exists():
        with _archive_lock(directory):
            _clean_archives(directory)
            if ARCHIVE_TOKEN.fullmatch(token):
                path = directory / f"{token}.zip"
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    pass
                else:
                    if stat.S_ISREG(info.st_mode) and info.st_mtime >= time.time() - ARCHIVE_TTL_SECONDS:
                        return FileResponse(path, media_type="application/zip", filename=f"siftra-cnki-{token[:8]}.zip",
                                            headers=BASE_HEADERS, stat_result=info)
    raise ResourceError("archive_expired", 404)


def resource_routes(catalog, provider):
    async def archive_endpoint(request):
        try:
            if request.method in ("GET", "HEAD"):
                return await run_in_threadpool(_download_archive, request.path_params["token"])
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > ARCHIVE_BODY_LIMIT:
                    raise ResourceError("request_too_large", 413)
                raw.extend(chunk)
            try:
                value = json.loads(raw)
            except (ValueError, RecursionError) as exc:
                raise ResourceError("invalid_archive_request", 422) from exc
            items = _archive_items(value)
            peer = request.client.host if request.client else "unknown"
            result = await run_in_threadpool(_prepare_archive, catalog, provider, items, peer)
            return JSONResponse(result, headers=BASE_HEADERS)
        except ResourceError as exc:
            return JSONResponse({"error": exc.code}, status_code=exc.status, headers=BASE_HEADERS)
        except OSError:
            return JSONResponse({"error": "cnki_resource_unavailable"}, status_code=503, headers=BASE_HEADERS)

    def resources(paper):
        from .cnki_acquisition import acquisition_status
        value = provider.summary(paper)
        return {**value, "acquisition": acquisition_status(catalog.config, paper["paper_id"], value)}

    async def endpoint(request):
        cm = None
        try:
            paper = await run_in_threadpool(catalog.resource_paper, request.path_params["paper_id"])
            if paper is None:
                raise ResourceError("not_found", 404)
            action = request.url.path.rsplit("/", 1)[-1]
            version = request.query_params.get("version")
            headers = dict(BASE_HEADERS)
            if action == "resources":
                return JSONResponse(await run_in_threadpool(resources, paper), headers=headers)
            if action == "document":
                return JSONResponse(await run_in_threadpool(provider.document, paper, version), headers=headers)
            if "/assets/" in request.url.path:
                data, kind = await run_in_threadpool(provider.asset, paper, version, request.path_params["asset_id"])
            elif action == "body":
                data, kind = await run_in_threadpool(provider.body, paper, version), "text/html"
            elif action == "reader":
                import html
                url = f'/api/cnki/papers/{paper["paper_id"]}/files/pdf'
                # Native browser PDF rendering; no scripts, external URLs or tools.
                reader = ('<!doctype html><html lang="zh"><meta charset="utf-8"><title>PDF</title>'
                          f'<body><p><a href="{html.escape(url)}?download=1">下载 PDF</a></p>'
                          f'<object type="application/pdf" data="{html.escape(url)}" width="100%" height="900">'
                          f'<a href="{html.escape(url)}">打开 PDF</a></object></body></html>')
                # Validate readiness before returning a reader for a missing PDF.
                cm, _, _ = await run_in_threadpool(provider.pdf, paper)
                cm.__exit__(None, None, None)
                cm = None
                headers["Content-Security-Policy"] = "default-src 'none'; object-src 'self'; frame-src 'self'; frame-ancestors 'self'; base-uri 'none'"
                return HTMLResponse(reader, headers=headers)
            else:
                cm, stream, info = await run_in_threadpool(provider.pdf, paper)
                headers.update({"Accept-Ranges": "bytes", "Content-Disposition":
                                ('attachment' if request.query_params.get("download") == "1" else 'inline') +
                                f'; filename="paper-{paper["paper_id"]}.pdf"'})
                start, end, status_code = 0, info.st_size - 1, 200
                range_header = request.headers.get("range")
                if range_header:
                    match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", range_header)
                    if not match or not any(match.groups()):
                        raise ResourceError("invalid_pdf_range", 416)
                    if match[1]:
                        start = int(match[1])
                        end = min(end, int(match[2])) if match[2] else end
                    else:
                        start = max(0, info.st_size - int(match[2]))
                    if not 0 <= start <= end < info.st_size:
                        raise ResourceError("invalid_pdf_range", 416)
                    status_code = 206
                    headers["Content-Range"] = f"bytes {start}-{end}/{info.st_size}"
                headers["Content-Length"] = str(end - start + 1)
                if request.method == "HEAD":
                    cm.__exit__(None, None, None)
                    cm = None
                    return Response(status_code=status_code, media_type="application/pdf", headers=headers)
                def content(owned=cm):
                    try:
                        stream.seek(start)
                        remaining = end - start + 1
                        while remaining:
                            chunk = stream.read(min(1024**2, remaining))
                            if not chunk:
                                raise ResourceError("pdf_read_interrupted")
                            remaining -= len(chunk)
                            yield chunk
                    finally:
                        owned.__exit__(None, None, None)
                response = StreamingResponse(content(), status_code=status_code, media_type="application/pdf", headers=headers,
                                             background=BackgroundTask(cm.__exit__, None, None, None))
                cm = None
                return response
            headers.update({"Cache-Control": IMMUTABLE, "ETag": '"' + hashlib.sha256(data).hexdigest() + '"'})
            if request.headers.get("if-none-match") == headers["ETag"]:
                return Response(status_code=304, headers=headers)
            return Response(data, media_type=kind, headers=headers)
        except ResourceError as exc:
            headers = dict(BASE_HEADERS)
            if exc.status == 416:
                headers["Content-Range"] = f"bytes */{info.st_size}"
            return JSONResponse({"error": exc.code}, status_code=exc.status, headers=headers)
        except FileNotFoundError:
            return JSONResponse({"error": "resource_not_found"}, status_code=404, headers=BASE_HEADERS)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            # Translate at the HTTP boundary. Never send paths or internal traces.
            return JSONResponse({"error": "cnki_resource_unavailable"}, status_code=503, headers=BASE_HEADERS)
        finally:
            if cm is not None:
                cm.__exit__(None, None, None)

    prefix = "/api/cnki/papers/{paper_id:int}"
    return [Route(prefix + suffix, endpoint, methods=["GET", "HEAD"]) for suffix in (
        "/resources", "/document", "/body", "/assets/{asset_id}", "/files/pdf", "/pdf/reader")] + [
        Route("/api/resources/cnki/papers/{paper_id:int}/pdf", endpoint, methods=["GET", "HEAD"]),
        Route(ARCHIVE_PATH, archive_endpoint, methods=["POST"]),
        Route(ARCHIVE_PATH + "/{token}", archive_endpoint, methods=["GET"]),
    ]

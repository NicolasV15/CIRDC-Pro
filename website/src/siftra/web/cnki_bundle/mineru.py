"""MinerU 4.1 Tasks client and bounded, traversal-safe result import."""
from __future__ import annotations

import json
import stat
import time
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urljoin, urlsplit

import requests

from .converter import file_sha256

MAX_RESULT_BYTES = 512 * 1024**2
HEADINGS = {"doc_title", "paragraph_title", "title", "heading"}
PAGE_FURNITURE = {"header", "footer", "page_number", "page_header", "page_footer"}


class MinerUError(RuntimeError):
    pass


def _origin(url):
    p = urlsplit(url)
    if p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password:
        raise MinerUError("invalid_mineru_url")
    return p.scheme, p.hostname.lower(), p.port or (443 if p.scheme == "https" else 80)


def safe_unpack(archive, destination):
    destination = Path(destination)
    with zipfile.ZipFile(archive) as bundle:
        if len(bundle.infolist()) > 20000 or sum(v.file_size for v in bundle.infolist()) > MAX_RESULT_BYTES:
            raise MinerUError("mineru_archive_limit")
        seen = set()
        for member in bundle.infolist():
            path = PurePosixPath(member.filename)
            if (path.is_absolute() or ".." in path.parts or "\\" in member.filename or ":" in member.filename
                    or stat.S_ISLNK(member.external_attr >> 16) or member.filename in seen):
                raise MinerUError("unsafe_mineru_archive")
            seen.add(member.filename)
        bundle.extractall(destination)


def fetch_output(pdf_path, destination, config, *, session=None, clock=time.monotonic, sleep=time.sleep):
    """Submit once. Upload once. Fail explicitly on any failed file or timeout.

    Secrets are attached only to the configured API origin; redirects are refused.
    The endpoint, token and optional object-storage origins live in private config.
    """
    pdf_path, destination = Path(pdf_path), Path(destination)
    endpoint = config["endpoint"].rstrip("/")
    api_origin = _origin(endpoint)
    allowed = {api_origin, *(_origin(u) for u in config.get("allowed_origins", []))}
    budget = float(config.get("poll_budget", 900))
    if not 0 < budget <= 900 or not 0 < float(config.get("poll_interval", 2)) <= 30:
        raise MinerUError("invalid_mineru_budget")
    deadline = clock() + budget
    owned = session is None
    session = session or requests.Session()
    # Do not inherit machine proxies or netrc credentials into private uploads.
    session.trust_env = False
    token = config.get("api_key")

    def request(method, url, *, headers=None, **kwargs):
        url = urljoin(endpoint + "/", url)
        origin = _origin(url)
        if origin not in allowed:
            raise MinerUError("unapproved_mineru_origin")
        remaining = deadline - clock()
        if remaining <= 0:
            raise MinerUError("mineru_poll_timeout")
        headers = dict(headers or {})
        if origin != api_origin and any(k.lower() == "authorization" for k in headers):
            raise MinerUError("cross_origin_upload_authorization")
        if token and origin == api_origin:
            headers["Authorization"] = "Bearer " + token
        response = session.request(method, url, headers=headers, timeout=min(30, remaining),
                                   allow_redirects=False, **kwargs)
        if not 200 <= response.status_code < 300:
            response.close()
            raise MinerUError(f"mineru_http:{response.status_code}")
        return response

    def json_request(method, url, **kwargs):
        with request(method, url, **kwargs) as response:
            return response.json()

    try:
        receipt = json_request("POST", endpoint + "/v1/tasks", json={
            "files": [{"file_name": "paper.pdf", "bytes": pdf_path.stat().st_size,
                       "sha256sum": file_sha256(pdf_path)}],
            "ocr_mode": config.get("ocr_mode", "auto"), "output_formats": ["default"],
            **({"tier": config["tier"]} if "tier" in config else {}),
        })
        task_id = receipt["task_id"]
        status_url = endpoint + "/v1/tasks/" + quote(task_id, safe="")
        if len(receipt["files"]) != 1:
            raise MinerUError("mineru_file_count_mismatch")
        file_id = receipt["files"][0]["file_id"]
        snapshot, uploaded = receipt, False
        while True:
            files = snapshot["files"]
            if len(files) != 1 or files[0]["file_id"] != file_id:
                raise MinerUError("mineru_file_identity_mismatch")
            file = files[0]
            state = file["status"]
            if state in {"failed", "canceled"} or snapshot.get("error"):
                raise MinerUError("mineru_file_failed")
            if state == "completed" and "result_url" in file:
                version = file.get("parse", {}).get("parser_version", "")
                if not version.startswith(("4.1.", "4.2.")):
                    raise MinerUError("mineru_version_mismatch")
                destination.mkdir(parents=True, exist_ok=True)
                archive = destination / "result.zip"
                with request("GET", file["result_url"], stream=True) as response, archive.open("wb") as output:
                    total = 0
                    for chunk in response.iter_content(1024 * 1024):
                        total += len(chunk)
                        if total > MAX_RESULT_BYTES or clock() > deadline:
                            raise MinerUError("mineru_result_limit")
                        output.write(chunk)
                safe_unpack(archive, destination)
                archive.unlink()
                return {"task_id": task_id, "file_id": file_id, "parser_version": version}
            if state == "waiting-file" and file.get("upload") and not uploaded:
                upload = file["upload"]
                with pdf_path.open("rb") as stream, request("PUT", upload["url"], headers=upload.get("headers"), data=stream):
                    pass
                uploaded = True
            elif state not in {"waiting-file", "queued", "pending", "running", "completed"}:
                raise MinerUError("unknown_mineru_state")
            if clock() >= deadline:
                raise MinerUError("mineru_poll_timeout")
            sleep(min(float(config.get("poll_interval", 2)), max(0, deadline - clock())))
            snapshot = json_request("GET", status_url)
    except requests.RequestException as exc:
        raise MinerUError("mineru_transport_error") from exc
    finally:
        if owned:
            session.close()


def read_output(directory):
    """Read one result: current Structured Content, legacy Content List, or MD."""
    root = Path(directory).resolve(strict=True)
    paths = sorted(root.rglob("*"))
    if len(paths) > 20000:
        raise MinerUError("mineru_directory_limit")
    total = 0
    for path in paths:
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise MinerUError("unsafe_mineru_path")
        if path.is_file():
            total += path.stat().st_size
    if total > MAX_RESULT_BYTES:
        raise MinerUError("mineru_directory_limit")
    structured = [p for p in paths if p.name == "structured_content.json"]
    legacy = [p for p in paths if p.name.endswith("content_list.json")]
    candidates = structured or legacy
    if len(candidates) > 1:
        raise MinerUError("ambiguous_mineru_output")
    if candidates:
        path = candidates[0]
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data, path.parent, {"format": "content_list", "sha256": file_sha256(path)}
        if data.get("is_full_document") is False:
            raise MinerUError("partial_mineru_document")
        blocks = []
        for page in data["pages"]:
            for block in page["blocks"]:
                block = dict(block, page_idx=page["page_idx"])
                kind = block.get("type")
                if kind in PAGE_FURNITURE:
                    continue
                content = block.get("content", "")
                if kind in HEADINGS | {"text", "paragraph"} and isinstance(content, str):
                    block["text"] = content
                elif kind in {"image", "table", "chart"}:
                    block["img_path"] = block.get("img_path") or block.get("image_source")
                    if isinstance(content, dict):
                        block["img_path"] = block.get("img_path") or content.get("image_path") or content.get("img_path")
                        block["table_body"] = block.get("table_body") or content.get("html")
                    elif kind == "table" and isinstance(content, str):
                        block["table_body"] = content
                    if not block.get("image_caption") and block.get("captions"):
                        captions = [v.get("content") if isinstance(v, dict) else v for v in block["captions"]]
                        block["image_caption"] = [v for v in captions if isinstance(v, str) and v.strip()]
                elif kind in {"equation", "interline_equation"} and isinstance(content, str):
                    block["text"] = content
                if kind in HEADINGS:
                    block["text_level"] = max(1, min(6, int(block.get("level") or 1)))
                bbox = block.get("bbox")
                if ("bbox_space" not in block and isinstance(bbox, list) and len(bbox) == 4
                        and all(isinstance(v, (int, float)) and v <= 1.05 for v in bbox)):
                    block["bbox_space"] = "normalized_1"
                blocks.append(block)
        return blocks, path.parent, {"format": "structured_content", "sha256": file_sha256(path)}
    markdown = [p for p in paths if p.suffix.lower() == ".md"]
    if len(markdown) != 1:
        raise MinerUError("missing_or_ambiguous_mineru_output")
    path = markdown[0]
    return [{"type": "markdown", "text": path.read_text(encoding="utf-8")}], path.parent, {
        "format": "markdown", "sha256": file_sha256(path), "page_mapping": "unavailable"}

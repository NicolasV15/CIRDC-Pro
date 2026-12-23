"""Public receipts for CNKI acquisition through the loopback coordinator."""

import http.client
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

READER_REQUESTS = "/api/cnki/requests"
AGENT_REQUESTS = "/api/agent/v1/cnki/requests"
ACTIVE_STATES = ("queued", "downloading", "staged", "converting")
COUNT_FIELDS = (*ACTIVE_STATES, "ready_total", "challenge_paused", "unsupported_drm", "unavailable", "failed")
_NEXT_ACTION = {
    **dict.fromkeys(ACTIVE_STATES, "wait"),
    "not_fetched": "ensure", "ready": "done", "unsupported_drm": "stop", "failed": "retry",
    **dict.fromkeys(("challenge_paused", "unavailable", "not_configured"), "contact_administrator"),
}
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_REDACT = re.compile(
    r"""(?ix)
      \b[a-z][a-z0-9+.-]*://[^\s"'<>]+
      | \bBearer\s+[^\s,;}]+
      | \b(?:token|password|secret|cookie)["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^\s,;}]+)
      | "(?:[a-z]:[\\/]|\\\\|/)[^"]+"
      | '(?:[a-z]:[\\/]|\\\\|/)[^']+'
      | (?<!\w)(?:[a-z]:[\\/]|\\\\|/)[^\s"'<>]+
      | (?<![\w:])(?:[a-f0-9]{0,4}:){2,}[a-f0-9:.]*(?:%[\w.-]+)?
      | (?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?!\d)
    """
)
_METADATA = ("cnki_id", "db_code", "title", "author", "institution", "doi", "cnki_url")
_MAX_REPLY = 256 * 1024


class AcquisitionError(ValueError):
    def __init__(self, code, status):
        super().__init__(code)
        self.code, self.status = code, status


def _profile(config):
    if isinstance(config, dict):
        return config
    if config:
        try:
            value = json.loads(Path(config).expanduser().read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, RuntimeError):
            return {}
    return {}


def _settings(config):
    from ..compat import env_get
    profiles = [config] if config is not None else [
        env_get("SIFTRA_CNKI_ADMIN_CONFIG", "CIRDC_CNKI_ADMIN_CONFIG"),
        env_get("SIFTRA_CNKI_READER_CONFIG", "CIRDC_CNKI_READER_CONFIG"),
    ]
    url, token = None, None
    for profile in profiles:
        cfg = _profile(profile)
        nested = cfg.get("coordinator")
        nested = nested if isinstance(nested, dict) else {}
        url = cfg.get("coordinator_url") or nested.get("url")
        token = cfg.get("coordinator_internal_token") or nested.get("internal_token")
        if url or token:
            break
    url = url or env_get("SIFTRA_CNKI_COORDINATOR_URL", "CIRDC_CNKI_COORDINATOR_URL")
    token = token or env_get("SIFTRA_CNKI_INTERNAL_TOKEN", "CIRDC_CNKI_INTERNAL_TOKEN") or None
    if (not isinstance(url, str) or re.search(r"[\x00-\x20\x7f?#]", url)
            or (token is not None and (not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token)))):
        return None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                or parsed.port is None or parsed.port == 0 or parsed.username is not None
                or parsed.password is not None
                or not re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\]):[0-9]+", parsed.netloc, re.I)):
            return None
    except ValueError:
        return None
    return parsed.hostname, parsed.port, token


def is_configured(config):
    return _settings(config) is not None


def _call(settings, method, path, data=None):
    host, port, token = settings
    headers = {"Accept": "application/json"}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-CNKI-Internal-Token"] = token
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request(method, "/v1/cnki/fulltext" + path, body=body, headers=headers)
        reply = conn.getresponse()
        if reply.status == 404:
            raise AcquisitionError("not_found", 404)
        if not 200 <= reply.status < 300:
            return None
        raw = reply.read(_MAX_REPLY + 1)
        value = json.loads(raw) if len(raw) <= _MAX_REPLY else None
        return value if isinstance(value, dict) else None
    except AcquisitionError:
        raise
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return None
    finally:
        conn.close()


def _text(value, token):
    if not isinstance(value, str):
        return None
    value = "".join(char if char.isprintable() else " " if char.isspace() else "" for char in value)
    if token:
        value = value.replace(token, "[redacted]")
    return _REDACT.sub("[redacted]", value).strip()[:256] or None


def _positive(value):
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,64}", value):
        return int(value) or None
    return None


def _receipt(data, *, paper_id=None, status_prefix=READER_REQUESTS, token=None):
    state = data.get("state")
    if not isinstance(state, str) or state not in _NEXT_ACTION:
        return _offline(paper_id)
    request_id = data.get("request_id")
    if (not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id)
            or token and token in request_id):
        request_id = None
    delay = _positive(data.get("retry_after")) or _positive(data.get("retry_after_seconds"))
    updated = data.get("updated_at")
    iso_timestamp = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})?"
    if not isinstance(updated, str) or not re.fullmatch(iso_timestamp, updated, re.ASCII):
        updated = None
    next_action = data.get("next_action")
    if next_action not in _NEXT_ACTION.values():
        next_action = _NEXT_ACTION[state]
    paper_id = paper_id if paper_id is not None else _positive(data.get("paper_id"))
    from .agent_ingestion import sanitize_queue
    queue_info = sanitize_queue(data.get("queue")) if isinstance(data.get("queue"), dict) else None
    return {
        "schema_version": 1, "request_id": request_id, "paper_id": str(paper_id) if paper_id is not None else None,
        "state": state, "queue_position": _positive(data.get("queue_position")),
        **({"queue": queue_info} if queue_info is not None else {}),
        "retry_after": delay,
        "retry_after_seconds": delay, "status_url": f"{status_prefix}/{request_id}" if request_id else None,
        "next_action": next_action, "error": _text(data.get("error"), token), "updated_at": updated,
    }


def _offline(paper_id=None):
    return _receipt({"state": "unavailable", "retry_after": 5, "next_action": "wait",
                     "error": "cnki_coordinator_unavailable"}, paper_id=paper_id)


def ensure_paper(config, paper, *, origin="reader", retry=False, status_prefix=READER_REQUESTS):
    paper_id = int(paper["paper_id"])
    settings = _settings(config)
    if settings is None:
        return _receipt({"state": "not_configured", "error": "cnki_acquisition_not_configured"}, paper_id=paper_id)
    payload = {key: paper.get(key) for key in _METADATA}
    payload.update(paper_id=paper_id, kns_filename=paper.get("kns_filename") or paper.get("filename"),
                   origin=origin, retry=bool(retry))
    value = _call(settings, "POST", "/ensure", payload)
    return (_receipt(value, paper_id=paper_id, status_prefix=status_prefix, token=settings[2])
            if value is not None else _offline(paper_id))


def paper_status(config, paper_id, *, status_prefix=READER_REQUESTS):
    paper_id = int(paper_id)
    settings = _settings(config)
    if settings is None:
        return _receipt({"state": "not_configured"}, paper_id=paper_id)
    try:
        value = _call(settings, "GET", f"/papers/{paper_id}")
    except AcquisitionError:
        value = {"state": "not_fetched"}
    return (_receipt(value, paper_id=paper_id, status_prefix=status_prefix, token=settings[2])
            if value is not None else _offline(paper_id))


def request_status(config, request_id, *, status_prefix=READER_REQUESTS):
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise AcquisitionError("invalid_request_id", 422)
    settings = _settings(config)
    if settings is None:
        return _receipt({"state": "not_configured", "error": "cnki_acquisition_not_configured"})
    value = _call(settings, "GET", f"/requests/{request_id}")
    return (_receipt(value, status_prefix=status_prefix, token=settings[2])
            if value is not None else _offline())


def queue_counts(value):
    value = value if isinstance(value, dict) else {}
    return {key: _positive(value.get(key)) or 0 for key in COUNT_FIELDS}


def overview(config):
    settings = _settings(config)
    if settings is not None:
        try:
            value = _call(settings, "GET", "/overview")
        except AcquisitionError:
            value = None
        if value is not None and value.get("configured") is not False and isinstance(value.get("counts"), dict):
            items = value.get("items")
            token = settings[2]
            return {"configured": True, "counts": queue_counts(value.get("counts")),
                    "items": [{**_receipt(item, token=token), "title": _text(item.get("title"), token)}
                              for item in items[:20] if isinstance(item, dict)] if isinstance(items, list) else []}
    return {"configured": False, "counts": queue_counts(None), "items": []}


def _pdf_ready(resources):
    return resources.get("resources", {}).get("pdf", {}).get("state") == "ready"


def acquisition_status(config, paper_id, resources, *, status_prefix=READER_REQUESTS):
    if _pdf_ready(resources):
        return _receipt({"state": "ready"}, paper_id=paper_id, status_prefix=status_prefix)
    return paper_status(config, paper_id, status_prefix=status_prefix)


def _response(value, *, ensure=False):
    status = 200
    if value["state"] == "not_configured" or (value["state"] == "unavailable"
                                               and value["error"] == "cnki_coordinator_unavailable"):
        status = 503
    elif ensure and value["state"] in ACTIVE_STATES:
        status = 202
    headers = {"Cache-Control": "no-store"}
    if value["retry_after"]:
        headers["Retry-After"] = str(value["retry_after"])
    return JSONResponse(value, status_code=status, headers=headers)


def acquisition_routes(catalog):
    if catalog is None:
        return []

    async def ensure(request):
        paper_id = request.path_params["paper_id"]
        try:
            paper = await run_in_threadpool(catalog.paper, paper_id=paper_id)
            if paper is None:
                raise AcquisitionError("not_found", 404)
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 1024:
                    raise AcquisitionError("request_too_large", 413)
                raw.extend(chunk)
            try:
                data = json.loads(raw) if raw else {}
            except (ValueError, RecursionError) as exc:
                raise AcquisitionError("invalid_request", 422) from exc
            if not isinstance(data, dict) or type(data.get("retry", False)) is not bool:
                raise AcquisitionError("invalid_request", 422)
            retry = data.get("retry", False)
            agent = request.url.path.startswith("/api/agent/v1/")
            resources = paper.get("resources") or {}
            if _pdf_ready(resources) and not retry:
                if agent:
                    from .cnki_agent import agent_resource_summary
                    resources = agent_resource_summary(resources, paper_id)
                return _response({**_receipt({"state": "ready"}, paper_id=paper_id,
                                             status_prefix=AGENT_REQUESTS if agent else READER_REQUESTS),
                                  "resources": resources})
            value = await run_in_threadpool(ensure_paper, catalog.config, paper, retry=retry,
                                            origin="agent" if agent else "reader",
                                            status_prefix=AGENT_REQUESTS if agent else READER_REQUESTS)
            return _response(value, ensure=True)
        except AcquisitionError as exc:
            return JSONResponse({"error": exc.code}, status_code=exc.status)

    async def status(request):
        prefix = AGENT_REQUESTS if request.url.path.startswith("/api/agent/v1/") else READER_REQUESTS
        try:
            value = await run_in_threadpool(request_status, catalog.config, request.path_params["request_id"],
                                            status_prefix=prefix)
            return _response(value)
        except AcquisitionError as exc:
            return JSONResponse({"error": exc.code}, status_code=exc.status)

    return [
        Route("/api/cnki/papers/{paper_id:int}/resources/ensure", ensure, methods=["POST"]),
        Route("/api/cnki/papers/{paper_id:int}/ensure", ensure, methods=["POST"]),
        Route(READER_REQUESTS + "/{request_id}", status),
        Route("/api/agent/v1/cnki/papers/{paper_id:int}/ensure", ensure, methods=["POST"]),
        Route(AGENT_REQUESTS + "/{request_id}", status),
    ]

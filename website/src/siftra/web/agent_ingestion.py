"""Sanitized, read-only ingestion status & QueueProgress helpers for Agent APIs."""
import math
import re
import threading
import time
from urllib.parse import urlsplit

import requests

from .maintenance import enabled as maintenance_enabled, options as maintenance_options

PREFIX = '/api/agent/v1'
QUEUE_STATES = {'running', 'queued', 'retry_wait', 'paused', 'circuit_open', 'no_workers', 'stalled'}
CATALOG_STATES = {'healthy', 'running', 'blocked', 'quarantined', 'stale'}
ETA_REASONS = {
    'no_active_workers',
    'circuit_open',
    'queue_paused',
    'insufficient_samples',
    'retry_backoff',
    'catalog_blocked',
}
SOURCES = {'all', 'ieee', 'arxiv', 'cnki'}

_CACHE_LOCK = threading.Lock()
_SUMMARY_CACHE = {}
_SUMMARY_TTL_SECONDS = 5.0


def _nonneg_int(value):
    if type(value) is int and value >= 0:
        return value
    return None


def _pos_int(value):
    if type(value) is int and value > 0:
        return value
    return None


def _finite_number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def sanitize_queue(value):
    """Allow-list sanitize a QueueProgress dict from any resource or ingestion backend."""
    if not isinstance(value, dict):
        return None
    state = value.get('queue_state')
    if state not in QUEUE_STATES:
        return None
    position = _pos_int(value.get('position'))
    ahead = _nonneg_int(value.get('ahead_count'))
    if position is None and ahead is not None:
        position = ahead + 1
    if ahead is None and position is not None:
        ahead = max(0, position - 1)
    if position is None or ahead is None:
        return None
    total = _pos_int(value.get('queue_total'))
    workers = _nonneg_int(value.get('active_workers'))
    eta = _pos_int(value.get('eta_seconds'))
    eta_range = value.get('eta_range_seconds')
    if (isinstance(eta_range, list) and len(eta_range) == 2
            and _pos_int(eta_range[0]) is not None and _pos_int(eta_range[1]) is not None):
        eta_range = [eta_range[0], eta_range[1]]
    else:
        eta_range = None
    basis = value.get('eta_basis')
    if not isinstance(basis, str) or not re.fullmatch(r'[a-z0-9_]{1,48}', basis):
        basis = None
    samples = _nonneg_int(value.get('eta_sample_size'))
    reason = value.get('eta_unavailable_reason')
    if reason not in ETA_REASONS:
        reason = None
    sampled = _finite_number(value.get('sampled_at'))
    return {
        'queue_state': state,
        'position': position,
        'ahead_count': ahead,
        'queue_total': total if total is not None else max(position, ahead + 1),
        'active_workers': workers if workers is not None else 0,
        'eta_seconds': eta,
        'eta_range_seconds': eta_range if eta is not None else None,
        'eta_basis': basis if eta is not None else None,
        'eta_sample_size': samples if samples is not None else 0,
        'eta_unavailable_reason': None if eta is not None else reason,
        'sampled_at': sampled,
    }


def fetch_coordinator_ingestion(config, *, now=None, force=False, read_timeout=3.0):
    """Fetch sanitized ingestion summary from local loopback coordinator with 5s TTL cache.

    Never raises: malformed configuration or transient timeouts degrade cleanly to None.
    """
    try:
        if config is None or not maintenance_enabled(config):
            return None
        setting = maintenance_options(config)
        base = str(setting.get('coordinator') or '').strip()
        address = urlsplit(base)
        if address.scheme != 'http' or address.hostname not in ('127.0.0.1', 'localhost'):
            return None
        now = time.time() if now is None else float(now)
        if not force:
            with _CACHE_LOCK:
                cached = _SUMMARY_CACHE.get(base)
                if cached and now - cached[0] < _SUMMARY_TTL_SECONDS:
                    return cached[1]
        with requests.Session() as session:
            session.trust_env = False
            try:
                resp = session.get(
                    base.rstrip('/') + '/v1/public/ingestion-summary',
                    timeout=(min(1.0, float(read_timeout)), float(read_timeout)),
                )
                data = resp.json() if resp.status_code == 200 else None
            except Exception:
                data = None
            if not isinstance(data, dict):
                data = None
        with _CACHE_LOCK:
            _SUMMARY_CACHE[base] = (now, data)
        return data
    except Exception:
        return None


def _sanitize_catalog(raw_catalog):
    out = {}
    if not isinstance(raw_catalog, dict):
        return out
    for key, entry in raw_catalog.items():
        if not isinstance(key, str) or not re.fullmatch(r'(?:Conferences|Journals):[0-9]{4}', key):
            continue
        if not isinstance(entry, dict):
            continue
        state = entry.get('state')
        if state not in CATALOG_STATES:
            state = 'healthy'
        year = _pos_int(entry.get('year'))
        last_ok = _finite_number(entry.get('last_success_at'))
        out[key] = {
            'kind': 'Conferences' if key.startswith('Conferences:') else 'Journals',
            'year': year,
            'state': state,
            'stale': bool(entry.get('stale')),
            'last_success_at': last_ok,
            'consecutive_failures': _nonneg_int(entry.get('consecutive_failures')) or 0,
        }
    return out


def _sanitize_queues(raw_queues):
    out = []
    if not isinstance(raw_queues, list):
        return out
    for entry in raw_queues:
        if not isinstance(entry, dict):
            continue
        scope = entry.get('scope')
        if not isinstance(scope, str) or not re.fullmatch(r'[a-z][a-z0-9_:]{0,48}', scope):
            continue
        status = str(entry.get('status') or 'idle')
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,31}', status):
            status = 'unknown'
        eta = _pos_int(entry.get('eta_seconds'))
        eta_range = entry.get('eta_range_seconds')
        if not (isinstance(eta_range, list) and len(eta_range) == 2
                and _pos_int(eta_range[0]) is not None and _pos_int(eta_range[1]) is not None):
            eta_range = None
        reason = entry.get('eta_unavailable_reason')
        if reason not in ETA_REASONS:
            reason = None
        basis = entry.get('eta_basis')
        if not isinstance(basis, str) or not re.fullmatch(r'[a-z0-9_]{1,48}', basis):
            basis = None
        out.append({
            'scope': scope,
            'status': status,
            'pending': _nonneg_int(entry.get('pending')) or 0,
            'running': _nonneg_int(entry.get('running')) or 0,
            'done': _nonneg_int(entry.get('done')) or 0,
            'total': _nonneg_int(entry.get('total')) or 0,
            'active_workers': _nonneg_int(entry.get('active_workers')) or 0,
            'eta_seconds': eta,
            'eta_range_seconds': eta_range if eta is not None else None,
            'eta_basis': basis if eta is not None else None,
            'eta_sample_size': _nonneg_int(entry.get('eta_sample_size')) or 0,
            'eta_unavailable_reason': None if eta is not None else reason,
        })
    return out


def _match_shard(shard, *, tokens, year, publication_number):
    if year is not None and shard.get('year') != year:
        return False
    if publication_number:
        if (shard.get('series_number') != publication_number
                and shard.get('edition_number') != publication_number):
            return False
    if tokens:
        haystack = ' '.join(
            str(shard.get(k) or '') for k in ('venue_title', 'series_number', 'edition_number', 'year')
        ).lower()
        if not all(tok in haystack for tok in tokens):
            return False
    return True


def _parse_count(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return 0


def _index_catching_up(index_status):
    if not callable(index_status):
        return False
    try:
        info = index_status() or {}
        if not isinstance(info, dict):
            return False
        phase = str(info.get('phase') or '')
        backlog = max(
            _parse_count(info.get('backlog')),
            _parse_count(info.get('queued')),
            _parse_count(info.get('pending')),
        )
        return phase in ('catching_up', 'indexing', 'building', 'upgrading') or backlog > 0
    except Exception:
        return False


def build_not_found_hint(config, *, source='ieee', index_status=None, summary=None):
    """Lightweight, non-throwing hint attached to 404 not_found responses."""
    try:
        if source != 'ieee':
            return {
                'source': source,
                'available': True,
                'active_ingestion': False,
                'note': 'Check ingestion_status_url for current catalog synchronization state.',
            }
        raw = summary if summary is not None else fetch_coordinator_ingestion(config, read_timeout=1.0)
        catching_up = _index_catching_up(index_status)
        if raw is None or raw.get('available') is False:
            return {
                'source': 'ieee',
                'available': False,
                'index_catching_up': catching_up,
                'note': 'Background ingestion status is temporarily unavailable.',
            }
        active = bool(raw.get('active_ingestion')) or catching_up
        new_venues = _nonneg_int(raw.get('active_new_venues_shards')) or 0
        stale = bool(raw.get('catalog_stale'))
        eta = _pos_int(raw.get('summary_eta_seconds'))
        if new_venues > 0:
            note = 'New conference/journal shards are currently being ingested; query ingestion_status_url with venue/year to check queue position and ETA.'
        elif stale:
            note = 'Recent publication catalog refresh is currently delayed or stale; query ingestion_status_url for details.'
        elif catching_up:
            note = 'Recently ingested papers are currently being indexed for search.'
        else:
            note = 'No new-venue ingestion backlog is active right now; query ingestion_status_url to confirm catalog freshness.'
        return {
            'source': 'ieee',
            'available': True,
            'active_ingestion': active,
            'active_new_venues_shards': new_venues,
            'catalog_stale': stale,
            'index_catching_up': catching_up,
            'summary_eta_seconds': eta,
            'note': note,
        }
    except Exception:
        return {
            'source': source,
            'available': False,
            'note': 'Background ingestion status is temporarily unavailable.',
        }


def build_ingestion_status(
    config,
    *,
    source='all',
    query='',
    venue='',
    year=None,
    publication_number='',
    index_status=None,
    arxiv_enabled=False,
    cnki_enabled=False,
    summary=None,
):
    """Build sanitized public response for GET /api/agent/v1/ingestion/status."""
    if source not in SOURCES:
        raise ValueError('invalid_source')
    if year is not None and (type(year) is not int or not 1900 <= year <= 2100):
        raise ValueError('invalid_year')
    if publication_number and (not isinstance(publication_number, str) or not re.fullmatch(r'[0-9]{1,64}', publication_number)):
        raise ValueError('invalid_publication_number')
    combined_query = ' '.join(part.strip() for part in (venue or '', query or '') if part and part.strip())
    if len(combined_query) > 128:
        raise ValueError('invalid_query')
    tokens = [tok for tok in re.split(r'\s+', combined_query.lower()) if tok]

    now = time.time()
    sources_out = {}
    matches = []

    if source in ('all', 'ieee'):
        raw = summary if summary is not None else fetch_coordinator_ingestion(config, now=now)
        catching_up = _index_catching_up(index_status)
        if raw is None or raw.get('available') is False:
            sources_out['ieee'] = {
                'available': False,
                'active_ingestion': catching_up,
                'index_catching_up': catching_up,
                'shards_truncated': False,
                'catalog': {},
                'queues': [],
            }
        else:
            sampled_at = _finite_number(raw.get('sampled_at'))
            sources_out['ieee'] = {
                'available': True,
                'sampled_at': sampled_at if sampled_at is not None else now,
                'active_workers': _nonneg_int(raw.get('active_workers')) or 0,
                'circuit_state': raw.get('circuit_state') if raw.get('circuit_state') in ('closed', 'open', 'half_open') else 'closed',
                'paused': bool(raw.get('paused')),
                'active_ingestion': bool(raw.get('active_ingestion')) or catching_up,
                'active_new_venues_shards': _nonneg_int(raw.get('active_new_venues_shards')) or 0,
                'catalog_stale': bool(raw.get('catalog_stale')),
                'index_catching_up': catching_up,
                'shards_truncated': bool(raw.get('shards_truncated')),
                'summary_eta_seconds': _pos_int(raw.get('summary_eta_seconds')),
                'catalog': _sanitize_catalog(raw.get('catalog')),
                'queues': _sanitize_queues(raw.get('queues')),
            }
            for item in raw.get('queued_shards') or []:
                if not isinstance(item, dict):
                    continue
                queue = sanitize_queue(item.get('queue'))
                if queue is None:
                    continue
                kind = item.get('kind')
                if kind not in ('Conferences', 'Journals'):
                    continue
                series = str(item.get('series_number') or '')
                if not series.isdigit():
                    continue
                edition = str(item.get('edition_number') or '')
                edition = edition if edition.isdigit() else None
                item_year = _pos_int(item.get('year'))
                title = str(item.get('venue_title') or '')[:240]
                scope = str(item.get('scope') or '')
                if not re.fullmatch(r'[a-z][a-z0-9_:]{0,48}', scope):
                    scope = 'fetch'
                sanitized = {
                    'source': 'ieee',
                    'kind': kind,
                    'series_number': series,
                    'edition_number': edition,
                    'year': item_year,
                    'venue_title': title,
                    'scope': scope,
                    'queue': queue,
                }
                if _match_shard(sanitized, tokens=tokens, year=year, publication_number=publication_number):
                    matches.append(sanitized)
                    if len(matches) >= 20:
                        break

    if source in ('all', 'arxiv') and arxiv_enabled:
        sources_out['arxiv'] = {
            'available': True,
            'cadence': 'daily_scheduled',
            'note': 'arXiv metadata synchronizes on a daily schedule; per-paper resource queues are reported on ensure/get_arxiv_request.',
        }

    if source in ('all', 'cnki') and cnki_enabled:
        sources_out['cnki'] = {
            'available': True,
            'cadence': 'shard_ingest',
            'note': 'CNKI thesis metadata ingests by curated shards; fulltext download queue positions and ETA are reported on ensure/get_cnki_request.',
        }

    return {
        'sampled_at': now,
        'filters': {
            'source': source,
            'query': query or None,
            'venue': venue or None,
            'year': year,
            'publication_number': publication_number or None,
        },
        'sources': sources_out,
        'matches': matches,
    }

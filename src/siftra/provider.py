"""Metadata provider contract, shared rate limiter, and entry-point loader.

Siftra does not bundle site-specific web scrapers. External metadata
providers register via the ``siftra.metadata_providers`` entry-point group
(with one-release fallback to ``cirdc.metadata_providers``).
"""
from importlib.metadata import entry_points
import threading
import time

from .compat import env_get, iter_entry_points


class UpstreamError(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class RequestLimiter:
    """One shared start-time budget across all fetch threads in a worker."""
    def __init__(self, interval, clock=None, sleep=None):
        self.interval = interval
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self.last = None
        self.lock = threading.Lock()
        self.first = None
        self.starts = 0
        self.min_spacing = None
        self.statuses = {}
        self.response_seconds = 0.0

    def wait(self):
        with self.lock:
            if self.last is not None:
                self.sleep(max(0, self.interval - (self.clock() - self.last)))
            now = self.clock()
            if self.last is not None:
                spacing = now - self.last
                self.min_spacing = spacing if self.min_spacing is None else min(self.min_spacing, spacing)
            else:
                self.first = now
            self.last = now
            self.starts += 1

    def record_status(self, status, seconds):
        with self.lock:
            key = str(status)
            self.statuses[key] = self.statuses.get(key, 0) + 1
            self.response_seconds += seconds

    def snapshot(self):
        with self.lock:
            completed = sum(self.statuses.values())
            return {
                'started': self.starts,
                'completed': completed,
                'statuses': dict(self.statuses),
                'configured_interval_seconds': self.interval,
                'minimum_start_spacing_seconds': self.min_spacing,
                'mean_start_spacing_seconds': (
                    (self.last - self.first) / (self.starts - 1) if self.starts > 1 else None
                ),
                'mean_response_seconds': self.response_seconds / completed if completed else None,
            }


class MetadataProvider:
    """Abstract interface implemented by external ``siftra.metadata_providers`` plugins."""

    def publication_year(self, kind, year):
        raise UpstreamError('provider_not_installed', 'No metadata provider plugin is installed')

    def search_all(self, number, year=None, extra='', split=True):
        raise UpstreamError('provider_not_installed', 'No metadata provider plugin is installed')

    def document(self, article_number):
        raise UpstreamError('provider_not_installed', 'No metadata provider plugin is installed')

    def bibliography(self, article_number):
        raise UpstreamError('provider_not_installed', 'No metadata provider plugin is installed')

    def relationships(self, article_number, direction):
        raise UpstreamError('provider_not_installed', 'No metadata provider plugin is installed')


def load_metadata_provider(config, session=None, limiter=None, name=None):
    """Load an installed metadata provider plugin from ``siftra.metadata_providers``."""
    selected = (name or env_get('SIFTRA_METADATA_PROVIDER', 'CIRDC_METADATA_PROVIDER') or 'ieee').strip()
    matches = iter_entry_points(
        'siftra.metadata_providers',
        'cirdc.metadata_providers',
        name=selected,
        loader=entry_points,
    )
    if not matches:
        raise UpstreamError(
            'provider_not_installed',
            f'Metadata provider plugin "{selected}" is not installed. '
            'Siftra does not bundle web scrapers; install an external '
            'siftra.metadata_providers plugin or import local metadata snapshots.',
        )
    if len(matches) > 1:
        raise UpstreamError(
            'provider_ambiguous',
            f'Multiple metadata provider plugins registered under "{selected}"',
        )
    factory = matches[0].load()
    return factory(config, session=session, limiter=limiter)


def IEEE(config, session=None, limiter=None):
    """Compatibility factory delegating to the installed ``ieee`` metadata provider plugin."""
    return load_metadata_provider(config, session=session, limiter=limiter, name='ieee')

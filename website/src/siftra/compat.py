"""One-release silent compatibility helpers for the CIRDC -> Siftra transition."""
from __future__ import annotations

from importlib.metadata import entry_points
import os
from pathlib import Path
import warnings

_WARNED: set[str] = set()


def _warn_once(key: str, message: str) -> None:
    if key not in _WARNED:
        _WARNED.add(key)
        warnings.warn(message, DeprecationWarning, stacklevel=3)


def env_get(primary: str, legacy: str | None = None, default=None):
    """Read primary ``SIFTRA_*`` env var, falling back to legacy ``CIRDC_*`` with a one-time warning."""
    if primary in os.environ:
        return os.environ[primary]
    if legacy is None and primary.startswith('SIFTRA_'):
        legacy = 'CIRDC_' + primary.removeprefix('SIFTRA_')
    if legacy and legacy in os.environ:
        _warn_once(f'env:{legacy}', f'Environment variable {legacy} is deprecated; use {primary} instead.')
        return os.environ[legacy]
    return default


def compat_path(primary: Path | str, legacy: Path | str) -> Path:
    """Return ``primary`` unless it does not exist and ``legacy`` exists."""
    primary_path = Path(primary).expanduser()
    legacy_path = Path(legacy).expanduser()
    if primary_path.exists():
        return primary_path
    if legacy_path.exists():
        _warn_once(f'path:{legacy_path}', f'Legacy path {legacy_path} is deprecated; migrate to {primary_path}.')
        return legacy_path
    return primary_path


def iter_entry_points(primary_group: str, legacy_group: str | None = None, *, entry_points_fn=None):
    """Yield entry points from ``primary_group`` first, falling back per name to ``legacy_group``."""
    lookup = entry_points_fn or entry_points
    if legacy_group is None and primary_group.startswith('siftra.'):
        legacy_group = 'cirdc.' + primary_group.removeprefix('siftra.')
    primary_items = list(lookup(group=primary_group))
    primary_names = {item.name for item in primary_items}
    yield from primary_items
    if legacy_group:
        legacy_items = [item for item in lookup(group=legacy_group) if item.name not in primary_names]
        if legacy_items:
            _warn_once(
                f'entry_points:{legacy_group}',
                f'Entry-point group {legacy_group} is deprecated; register under {primary_group}.',
            )
            yield from legacy_items


def cookie_get(cookies, primary: str, legacy: str | None = None, default=None):
    """Read primary ``siftra_*`` cookie, falling back to legacy ``cirdc_*`` with a one-time warning."""
    value = cookies.get(primary)
    if value:
        return value
    if legacy is None and primary.startswith('siftra_'):
        legacy = 'cirdc_' + primary.removeprefix('siftra_')
    if legacy:
        legacy_value = cookies.get(legacy)
        if legacy_value:
            _warn_once(f'cookie:{legacy}', f'Cookie {legacy} is deprecated; {primary} will be used.')
            return legacy_value
    return default


def header_get(headers, primary: str, legacy: str | None = None, default=None):
    """Read primary ``x-siftra-*`` header, falling back to legacy ``x-cirdc-*`` with a one-time warning."""
    value = headers.get(primary)
    if value:
        return value
    if legacy is None and primary.lower().startswith('x-siftra-'):
        legacy = 'x-cirdc-' + primary[len('x-siftra-'):]
    if legacy:
        legacy_value = headers.get(legacy)
        if legacy_value:
            _warn_once(f'header:{legacy.lower()}', f'Header {legacy} is deprecated; use {primary}.')
            return legacy_value
    return default

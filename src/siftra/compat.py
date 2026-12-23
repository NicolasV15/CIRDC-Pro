"""One-release compatibility helpers for legacy CIRDC_* settings, paths, and plugins."""
from importlib.metadata import entry_points
import logging
import os
from pathlib import Path
import warnings

_LOGGER = logging.getLogger('siftra.compat')
_WARNED: set[tuple[str, str]] = set()


def _warn_once(kind: str, legacy: str, primary: str) -> None:
    key = (kind, legacy)
    if key in _WARNED:
        return
    _WARNED.add(key)
    message = (
        f'{kind} "{legacy}" is deprecated and will be removed in a future release; '
        f'use "{primary}" instead.'
    )
    warnings.warn(message, DeprecationWarning, stacklevel=3)
    _LOGGER.warning(message)


def reset_warnings() -> None:
    """Clear once-per-process deprecation tracking (for tests)."""
    _WARNED.clear()


def env_get(primary: str, legacy: str | None = None, default=None):
    """Read primary SIFTRA_* environment variable, falling back to legacy CIRDC_*."""
    value = os.environ.get(primary)
    if value is not None:
        return value
    if legacy:
        legacy_value = os.environ.get(legacy)
        if legacy_value is not None:
            _warn_once('Environment variable', legacy, primary)
            return legacy_value
    return default


def compat_path(primary_path: Path | str, legacy_path: Path | str) -> Path:
    """Return primary_path if it exists; else fall back to legacy_path if present; else primary_path."""
    primary = Path(primary_path).expanduser()
    legacy = Path(legacy_path).expanduser()
    if primary.exists():
        return primary
    if legacy.exists():
        _warn_once('Path', str(legacy_path), str(primary_path))
        return legacy
    return primary


def iter_entry_points(primary_group: str, legacy_group: str | None = None, *, name: str | None = None, loader=None):
    """Iterate entry points from primary_group, falling back to legacy_group when not shadowed."""
    ep_fn = loader or entry_points
    primary_items = list(ep_fn(group=primary_group))
    if name is not None:
        primary_matches = [item for item in primary_items if item.name == name]
        if primary_matches or not legacy_group:
            return primary_matches
        legacy_matches = [item for item in ep_fn(group=legacy_group) if item.name == name]
        if legacy_matches:
            _warn_once('Entry-point group', legacy_group, primary_group)
        return legacy_matches
    if not legacy_group:
        return primary_items
    primary_names = {item.name for item in primary_items}
    legacy_items = [item for item in ep_fn(group=legacy_group) if item.name not in primary_names]
    if legacy_items:
        _warn_once('Entry-point group', legacy_group, primary_group)
    return [*primary_items, *legacy_items]

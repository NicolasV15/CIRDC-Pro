"""Tests for the public metadata provider contract, rate limiter, and plugin loader."""
import pytest

from siftra.config import Config
from siftra.provider import IEEE, MetadataProvider, RequestLimiter, UpstreamError, load_metadata_provider


class FakeEntryPoint:
    def __init__(self, name, factory):
        self.name = name
        self._factory = factory

    def load(self):
        return self._factory


def test_missing_provider_plugin_raises_clear_error(tmp_path, monkeypatch):
    monkeypatch.setattr('siftra.provider.entry_points', lambda group=None: [])
    config = Config(tmp_path, tmp_path / 'state')
    with pytest.raises(UpstreamError) as err:
        IEEE(config)
    assert err.value.code == 'provider_not_installed'


def test_ambiguous_provider_plugin_raises_error(tmp_path, monkeypatch):
    eps = [FakeEntryPoint('ieee', lambda *a, **kw: None), FakeEntryPoint('ieee', lambda *a, **kw: None)]
    monkeypatch.setattr('siftra.provider.entry_points', lambda group=None: eps)
    config = Config(tmp_path, tmp_path / 'state')
    with pytest.raises(UpstreamError) as err:
        load_metadata_provider(config, name='ieee')
    assert err.value.code == 'provider_ambiguous'


def test_entry_point_provider_is_loaded_with_arguments(tmp_path, monkeypatch):
    captured = {}

    def factory(config, session=None, limiter=None):
        captured.update(config=config, session=session, limiter=limiter)
        return 'plugin-instance'

    monkeypatch.setattr('siftra.provider.entry_points', lambda group=None: [FakeEntryPoint('ieee', factory)])
    config = Config(tmp_path, tmp_path / 'state')
    limiter = RequestLimiter(1.0)
    assert IEEE(config, session='s', limiter=limiter) == 'plugin-instance'
    assert captured == {'config': config, 'session': 's', 'limiter': limiter}


def test_request_limiter_enforces_interval_and_tracks_snapshot():
    now = [10.0]
    sleeps = []

    def clock():
        return now[0]

    def sleep(dt):
        sleeps.append(dt)
        now[0] += dt

    limiter = RequestLimiter(1.0, clock=clock, sleep=sleep)
    limiter.wait()
    limiter.record_status(200, 0.2)
    now[0] += 0.3
    limiter.wait()
    limiter.record_status(200, 0.4)
    snap = limiter.snapshot()
    assert sleeps == [pytest.approx(0.7)]
    assert snap['started'] == 2
    assert snap['completed'] == 2
    assert snap['statuses'] == {'200': 2}


def test_abstract_metadata_provider_raises_not_installed():
    base = MetadataProvider()
    with pytest.raises(UpstreamError) as err:
        base.publication_year('Journals', 2025)
    assert err.value.code == 'provider_not_installed'

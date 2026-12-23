"""Compatibility tests for one-release CIRDC -> Siftra migration helpers."""
from contextlib import contextmanager
import json
from pathlib import Path
import uuid
import warnings

import pytest

from siftra import compat, schema
from siftra.config import Config
from siftra.provider import load_metadata_provider
from siftra.store import Store


class FakeEntryPoint:
    def __init__(self, name, factory):
        self.name = name
        self._factory = factory

    def load(self):
        return self._factory


@pytest.fixture(autouse=True)
def _reset_compat_warnings():
    compat.reset_warnings()
    yield
    compat.reset_warnings()


def test_env_fallback_for_config_data_root_and_mysql(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    for prefix in ('SIFTRA_', 'CIRDC_'):
        for key in ('CONFIG', 'DATA_ROOT', 'MYSQL_HOST', 'MYSQL_PORT', 'MYSQL_DATABASE', 'MYSQL_USER', 'MYSQL_PASSWORD'):
            monkeypatch.delenv(prefix + key, raising=False)

    legacy_cfg = tmp_path / 'legacy.json'
    legacy_cfg.write_text(json.dumps({'workers': 2}), encoding='utf-8')
    legacy_root = tmp_path / 'legacy-data'
    legacy_root.mkdir()

    monkeypatch.setenv('CIRDC_CONFIG', str(legacy_cfg))
    monkeypatch.setenv('CIRDC_DATA_ROOT', str(legacy_root))
    monkeypatch.setenv('CIRDC_MYSQL_HOST', '127.0.0.1')
    monkeypatch.setenv('CIRDC_MYSQL_PORT', '3307')
    monkeypatch.setenv('CIRDC_MYSQL_DATABASE', 'legacy_db')
    monkeypatch.setenv('CIRDC_MYSQL_USER', 'legacy_user')
    monkeypatch.setenv('CIRDC_MYSQL_PASSWORD', 'legacy_pass')

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always', DeprecationWarning)
        cfg = Config.load()

    assert cfg.config_path == legacy_cfg.resolve()
    assert cfg.data_root == legacy_root.resolve()
    assert cfg.workers == 2
    assert cfg.mysql == {
        'host': '127.0.0.1',
        'port': 3307,
        'database': 'legacy_db',
        'user': 'legacy_user',
        'password': 'legacy_pass',
    }
    deprecations = [str(item.message) for item in caught if issubclass(item.category, DeprecationWarning)]
    assert any('CIRDC_CONFIG' in msg for msg in deprecations)
    assert any('CIRDC_DATA_ROOT' in msg for msg in deprecations)
    assert any('CIRDC_MYSQL_HOST' in msg for msg in deprecations)

    # Primary SIFTRA_* overrides legacy CIRDC_* without warning.
    compat.reset_warnings()
    primary_cfg = tmp_path / 'primary.json'
    primary_cfg.write_text(json.dumps({'workers': 3}), encoding='utf-8')
    primary_root = tmp_path / 'primary-data'
    primary_root.mkdir()
    monkeypatch.setenv('SIFTRA_CONFIG', str(primary_cfg))
    monkeypatch.setenv('SIFTRA_DATA_ROOT', str(primary_root))
    monkeypatch.setenv('SIFTRA_MYSQL_HOST', '127.0.0.2')
    monkeypatch.setenv('SIFTRA_MYSQL_PORT', '3308')
    monkeypatch.setenv('SIFTRA_MYSQL_DATABASE', 'siftra_db')
    monkeypatch.setenv('SIFTRA_MYSQL_USER', 'siftra_user')
    monkeypatch.setenv('SIFTRA_MYSQL_PASSWORD', 'siftra_pass')

    with warnings.catch_warnings(record=True) as caught_primary:
        warnings.simplefilter('always', DeprecationWarning)
        cfg2 = Config.load()

    assert cfg2.config_path == primary_cfg.resolve()
    assert cfg2.data_root == primary_root.resolve()
    assert cfg2.mysql['database'] == 'siftra_db'
    assert cfg2.mysql['port'] == 3308
    assert not [item for item in caught_primary if issubclass(item.category, DeprecationWarning)]


def test_default_config_and_state_dir_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    for prefix in ('SIFTRA_', 'CIRDC_'):
        for key in ('CONFIG', 'DATA_ROOT', 'MYSQL_HOST', 'MYSQL_PORT', 'MYSQL_DATABASE', 'MYSQL_USER', 'MYSQL_PASSWORD'):
            monkeypatch.delenv(prefix + key, raising=False)

    legacy_cfg = tmp_path / '.config/cirdc/config.json'
    legacy_cfg.parent.mkdir(parents=True)
    legacy_cfg.write_text(json.dumps({'data_root': str(tmp_path)}), encoding='utf-8')
    legacy_state = tmp_path / '.local/state/cirdc'
    legacy_state.mkdir(parents=True)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always', DeprecationWarning)
        cfg = Config.load()

    assert cfg.config_path == legacy_cfg.resolve()
    assert cfg.state_dir == legacy_state
    assert any('cirdc' in str(item.message) for item in caught)

    # When primary paths exist, they take precedence silently.
    compat.reset_warnings()
    primary_cfg = tmp_path / '.config/siftra/config.json'
    primary_cfg.parent.mkdir(parents=True)
    primary_cfg.write_text(json.dumps({'data_root': str(tmp_path)}), encoding='utf-8')
    primary_state = tmp_path / '.local/state/siftra'
    primary_state.mkdir(parents=True)

    with warnings.catch_warnings(record=True) as caught_primary:
        warnings.simplefilter('always', DeprecationWarning)
        cfg2 = Config.load()

    assert cfg2.config_path == primary_cfg.resolve()
    assert cfg2.state_dir == primary_state
    assert not [item for item in caught_primary if issubclass(item.category, DeprecationWarning)]


def test_metadata_provider_group_fallback_and_precedence(tmp_path, monkeypatch):
    monkeypatch.delenv('SIFTRA_METADATA_PROVIDER', raising=False)
    monkeypatch.delenv('CIRDC_METADATA_PROVIDER', raising=False)
    config = Config(tmp_path, tmp_path / 'state')

    # Only legacy cirdc.metadata_providers registered -> falls back with DeprecationWarning.
    legacy_ep = FakeEntryPoint('ieee', lambda cfg, session=None, limiter=None: 'legacy-ieee')

    def only_legacy(group=None):
        if group == 'cirdc.metadata_providers':
            return [legacy_ep]
        return []

    monkeypatch.setattr('siftra.provider.entry_points', only_legacy)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always', DeprecationWarning)
        assert load_metadata_provider(config) == 'legacy-ieee'
    assert any('cirdc.metadata_providers' in str(item.message) for item in caught)

    # Both siftra.metadata_providers and cirdc.metadata_providers registered -> siftra wins without warning.
    compat.reset_warnings()
    primary_ep = FakeEntryPoint('ieee', lambda cfg, session=None, limiter=None: 'siftra-ieee')

    def both_groups(group=None):
        if group == 'siftra.metadata_providers':
            return [primary_ep]
        if group == 'cirdc.metadata_providers':
            return [legacy_ep]
        return []

    monkeypatch.setattr('siftra.provider.entry_points', both_groups)
    with warnings.catch_warnings(record=True) as caught_primary:
        warnings.simplefilter('always', DeprecationWarning)
        assert load_metadata_provider(config) == 'siftra-ieee'
    assert not [item for item in caught_primary if issubclass(item.category, DeprecationWarning)]


class _FakeSchemaStore:
    """In-memory mock of Store queries used by schema.inspect() and schema.initialize()."""

    def __init__(self, application=None, empty=False, identity_table='siftra_identity', migrations=None):
        self.config = Config(Path('/tmp/data'), Path('/tmp/state'), {'database': 'test_db'})
        self._initializing = False
        self._schema_report = None
        if empty:
            self.tables = set()
        elif identity_table == 'both':
            self.tables = set(schema.CORE_TABLES) | {'siftra_identity', 'cirdc_identity'}
        elif identity_table is None:
            self.tables = set(schema.CORE_TABLES)
        else:
            self.tables = set(schema.CORE_TABLES) | {identity_table}
        marker = (
            None
            if empty or application is None
            else {
                'singleton': 1,
                'application': application,
                'schema_version': schema.MIGRATION_VERSION,
                'instance_id': str(uuid.uuid4()),
            }
        )
        self.identities = {}
        if marker is not None:
            if identity_table == 'both':
                self.identities['siftra_identity'] = [dict(marker)]
                self.identities['cirdc_identity'] = [dict(marker)]
            elif identity_table:
                self.identities[identity_table] = [dict(marker)]
        if migrations is not None:
            self.migrations = list(migrations)
        else:
            self.migrations = [] if empty else [1, 2, schema.MIGRATION_VERSION]
        self.db = self

    def commit(self):
        pass

    @contextmanager
    def lock(self, role='worker'):
        yield

    def require_schema(self, force=False):
        report = schema.inspect(self)
        if not report['compatible']:
            raise schema.SchemaError(report)
        return report

    def _table_spec(self, table):
        if table in ('siftra_identity', 'cirdc_identity'):
            return schema.CONTRACT['tables']['siftra_identity']
        return schema.CONTRACT['tables'][table]

    def execute(self, sql, params=()):
        upper = sql.strip().upper()
        if upper == 'SHOW FULL TABLES':
            return [{'Tables_in_test_db': name, 'Table_type': 'BASE TABLE'} for name in sorted(self.tables)]
        if upper.startswith('SHOW COLUMNS FROM `'):
            table = sql.split('`')[1]
            spec = self._table_spec(table)['columns']
            rows = []
            for field, col in spec.items():
                rows.append({
                    'Field': field,
                    'Type': col['type'],
                    'Null': 'YES' if col['nullable'] else 'NO',
                    'Default': col.get('default'),
                    'Extra': 'auto_increment' if col['auto_increment'] else '',
                })
            return rows
        if upper.startswith('SHOW INDEX FROM `'):
            table = sql.split('`')[1]
            spec = self._table_spec(table)['indexes']
            rows = []
            for key_name, idx in spec.items():
                for seq, (col_name, prefix) in enumerate(zip(idx['columns'], idx['prefixes']), 1):
                    rows.append({
                        'Key_name': key_name,
                        'Seq_in_index': seq,
                        'Non_unique': 0 if idx['unique'] else 1,
                        'Column_name': col_name,
                        'Sub_part': prefix,
                    })
            return rows
        if upper.startswith('SHOW CREATE TABLE `'):
            table = sql.split('`')[1]
            return [{'Create Table': f'CREATE TABLE `{table}` () ENGINE=InnoDB DEFAULT CHARSET=utf8mb4'}]
        if upper.startswith('SELECT VERSION FROM SCHEMA_MIGRATIONS'):
            return [{'version': v} for v in sorted(set(self.migrations))]
        if upper.startswith('SELECT SINGLETON,APPLICATION,SCHEMA_VERSION,INSTANCE_ID FROM '):
            table = sql.strip().split()[-1].strip('`')
            return list(self.identities.get(table, []))
        if upper.startswith('SELECT 1 AS PRESENT FROM `'):
            table = sql.split('`')[1]
            if table in ('siftra_identity', 'cirdc_identity'):
                return [{'present': 1}] if self.identities.get(table) else []
            return []
        if upper.startswith('CREATE TABLE '):
            tokens = sql.replace('(', ' ').split()
            table = tokens[5] if upper.startswith('CREATE TABLE IF NOT EXISTS ') else tokens[2]
            self.tables.add(table.strip('`'))
            return []
        if upper.startswith('RENAME TABLE '):
            parts = sql.split('`')
            old_t, new_t = parts[1], parts[3]
            self.tables.discard(old_t)
            self.tables.add(new_t)
            if old_t in self.identities:
                self.identities[new_t] = self.identities.pop(old_t)
            return []
        if upper.startswith('DROP TABLE '):
            table = sql.strip().split()[-1].strip('`')
            self.tables.discard(table)
            self.identities.pop(table, None)
            return []
        if upper.startswith('INSERT IGNORE INTO SCHEMA_MIGRATIONS'):
            self.migrations.append(params[0])
            return []
        if upper.startswith('INSERT INTO SIFTRA_IDENTITY'):
            self.identities['siftra_identity'] = [{
                'singleton': params[0],
                'application': params[1],
                'schema_version': params[2],
                'instance_id': params[3],
            }]
            return []
        raise AssertionError(f'Unexpected SQL in fake store: {sql}')


@pytest.mark.parametrize('identity_table', ['siftra_identity', 'cirdc_identity'])
@pytest.mark.parametrize('application', ['siftra', 'cirdc-pro'])
def test_identity_tables_accept_both_siftra_and_legacy_cirdc_pro(identity_table, application):
    store = _FakeSchemaStore(application=application, identity_table=identity_table)
    report = schema.inspect(store)
    assert report['state'] == 'ready'
    assert report['compatible'] is True
    assert report['identity']['application'] == application
    assert report['extra_tables'] == []


@pytest.mark.parametrize('identity_table', ['siftra_identity', 'cirdc_identity'])
def test_identity_table_rejects_unrelated_application(identity_table):
    store = _FakeSchemaStore(application='unrelated-app', identity_table=identity_table)
    report = schema.inspect(store)
    assert report['state'] == 'incompatible'
    assert report['compatible'] is False
    assert any(issue['rule'] == 'application_identity' for issue in report['issues'])


def test_ambiguous_dual_identity_tables_are_rejected():
    store = _FakeSchemaStore(application='siftra', identity_table='both')
    report = schema.inspect(store)
    assert report['state'] == 'incompatible'
    assert report['compatible'] is False
    assert {'table': 'siftra_identity', 'rule': 'ambiguous_identity_table'} in report['issues']


def test_db_init_writes_siftra_identity_and_preserves_ready_legacy_db():
    store = _FakeSchemaStore(empty=True)
    report = schema.initialize(store)
    assert report['state'] == 'ready'
    assert report['compatible'] is True
    assert report['identity']['application'] == 'siftra'
    assert 'siftra_identity' in store.tables
    assert 'cirdc_identity' not in store.tables

    legacy_store = _FakeSchemaStore(application='cirdc-pro', identity_table='cirdc_identity')
    legacy_report = schema.initialize(legacy_store)
    assert legacy_report['state'] == 'ready'
    assert legacy_report['compatible'] is True
    assert legacy_report['identity']['application'] == 'cirdc-pro'
    assert 'cirdc_identity' in legacy_store.tables
    assert 'siftra_identity' not in legacy_store.tables


def test_store_lock_names_include_siftra_and_legacy_cirdc_locks(tmp_path):
    store = Store.__new__(Store)
    store.config = Config(tmp_path / 'data', tmp_path / 'state', {'database': 'shared_corpus'})
    names = store.lock_names('worker')
    assert len(names) == 3
    assert names[0].startswith('siftra:db:')
    assert names[1].startswith('cirdc:db:')
    assert names[2].startswith('cirdc:')
    assert all(len(name) <= 64 for name in names)

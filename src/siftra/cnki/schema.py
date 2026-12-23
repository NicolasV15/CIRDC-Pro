"""Independent versioned MySQL contract for CNKI theses. Never migrates IEEE or arXiv."""
import hashlib
import json
import re
import uuid

import pymysql

APPLICATION = 'siftra-cnki'
ACCEPTED_APPLICATIONS = ('siftra-cnki', 'cirdc-cnki')
VERSION = 1

DDL = [
    '''CREATE TABLE cnki_identity (
       singleton TINYINT PRIMARY KEY, application VARCHAR(40) NOT NULL,
       instance_id CHAR(36) NOT NULL, schema_version INT NOT NULL)''',
    '''CREATE TABLE cnki_migrations (
       version INT PRIMARY KEY, ddl_sha256 CHAR(64) NOT NULL,
       applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)''',
    '''CREATE TABLE papers (
       id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
       cnki_id VARCHAR(96) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       db_code VARCHAR(16) NOT NULL DEFAULT 'CDMD',
       filename VARCHAR(80) CHARACTER SET ascii COLLATE ascii_bin NULL,
       kns_filename VARCHAR(80) CHARACTER SET ascii COLLATE ascii_bin NULL,
       unit_code VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
       issue_code VARCHAR(16) NULL,
       dedup_fingerprint CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       abstract_state VARCHAR(16) NOT NULL DEFAULT 'pending',
       keywords_state VARCHAR(16) NOT NULL DEFAULT 'pending',
       shard_dirty BOOLEAN NOT NULL DEFAULT 0,
       degree VARCHAR(16) NOT NULL DEFAULT 'unknown',
       title TEXT NULL, title_en TEXT NULL,
       author VARCHAR(255) NULL, advisors VARCHAR(512) NULL,
       institution VARCHAR(255) NULL, major VARCHAR(255) NULL,
       degree_year SMALLINT UNSIGNED NULL, clc_codes VARCHAR(255) NULL,
       keywords MEDIUMTEXT NULL, abstract MEDIUMTEXT NULL, abstract_en MEDIUMTEXT NULL,
       doi VARCHAR(160) CHARACTER SET ascii COLLATE ascii_bin NULL, cnki_url VARCHAR(512) NULL,
       document LONGTEXT NOT NULL CHECK (JSON_VALID(document)),
       source VARCHAR(32) NOT NULL,
       content_hash CHAR(64) NOT NULL, raw_hash CHAR(64) NOT NULL,
       raw_ref VARCHAR(1024) NOT NULL, batch_id CHAR(32) NOT NULL,
       normalizer_version VARCHAR(20) NOT NULL,
       deleted BOOLEAN NOT NULL DEFAULT 0,
       revision_count INT UNSIGNED NOT NULL DEFAULT 0,
       index_dirty BOOLEAN NOT NULL DEFAULT 1,
       UNIQUE KEY cnki_unique_id(cnki_id),
       KEY dirty_index(index_dirty,id),
       KEY degree_year_idx(degree,degree_year,id),
       KEY institution_year_idx(institution(64),degree_year,id),
       KEY filename_idx(filename),
       KEY kns_filename_idx(kns_filename),
       UNIQUE KEY doi_unique(doi),
       KEY dedup_fp_idx(dedup_fingerprint),
       KEY dirty_shard(shard_dirty,id),
       KEY abstract_pending_idx(abstract_state,db_code,degree_year,id),
       KEY unit_year_idx(unit_code,degree_year,id))''',
    '''CREATE TABLE paper_aliases (
       alias_kind VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       alias_value VARCHAR(160) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       paper_id BIGINT UNSIGNED NOT NULL,
       created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
       PRIMARY KEY(alias_kind,alias_value), KEY alias_paper_idx(paper_id))''',
    '''CREATE TABLE manifests (
       path VARCHAR(512) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
       shard_id VARCHAR(192) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       record_count INT UNSIGNED NOT NULL DEFAULT 0,
       coverage_status VARCHAR(24) NOT NULL DEFAULT 'partial',
       expected_total INT UNSIGNED NULL,
       synced_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
       KEY shard_status_idx(coverage_status,shard_id))''',
    '''CREATE TABLE paper_files (
       path VARCHAR(512) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       paper_id BIGINT UNSIGNED NOT NULL, ordinal INT UNSIGNED NOT NULL,
       PRIMARY KEY(path,paper_id), KEY file_lookup_by_paper(paper_id,path))''',
    '''CREATE TABLE observations (
       paper_id BIGINT UNSIGNED NOT NULL, source VARCHAR(32) NOT NULL,
       raw_hash CHAR(64) NOT NULL, raw_ref VARCHAR(1024) NOT NULL,
       batch_id CHAR(32) NOT NULL, accepted BOOLEAN NOT NULL,
       observed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
       PRIMARY KEY(paper_id,source,raw_hash), KEY batch_records(batch_id))''',
    '''CREATE TABLE jobs (
       id CHAR(32) PRIMARY KEY, kind VARCHAR(40) NOT NULL, status VARCHAR(24) NOT NULL,
       params LONGTEXT NOT NULL CHECK (JSON_VALID(params)),
       checkpoint LONGTEXT NOT NULL CHECK (JSON_VALID(checkpoint)),
       records BIGINT UNSIGNED NOT NULL DEFAULT 0, errors INT UNSIGNED NOT NULL DEFAULT 0,
       pause_requested BOOLEAN NOT NULL DEFAULT 0,
       started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
       updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
       completed_at TIMESTAMP NULL, KEY kind_state(kind,status))''',
    '''CREATE TABLE errors (
       id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, job_id CHAR(32) NOT NULL,
       code VARCHAR(64) NOT NULL, context LONGTEXT NOT NULL,
       raw_ref VARCHAR(1024) NULL, resolved BOOLEAN NOT NULL DEFAULT 0,
       created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
       KEY job_errors(job_id,resolved))''',
    '''CREATE TABLE sync_state (
       name VARCHAR(64) PRIMARY KEY, value LONGTEXT NOT NULL CHECK (JSON_VALID(value)),
       updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP)''',
]


REFERENCE_COLUMNS = {
    'cnki_reference_state': ('paper_id', 'state', 'version', 'source', 'total', 'expected_total',
                            'source_presence', 'empty_reason', 'checked_at', 'error', 'job_id'),
    'cnki_reference_snapshots': ('paper_id', 'version', 'source', 'state', 'total', 'expected_total',
                                'fetched_at', 'digest', 'path'),
    'cnki_references': ('paper_id', 'version', 'ordinal', 'target_kind', 'target_id',
                       'ref_doi', 'ref_arxiv_id', 'ref_cnki_key', 'data'),
}

DDL.extend([
    """CREATE TABLE cnki_reference_state (
       paper_id BIGINT UNSIGNED PRIMARY KEY, state VARCHAR(24) NOT NULL,
       version CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
       source VARCHAR(32) NULL, total INT UNSIGNED NOT NULL DEFAULT 0,
       expected_total INT UNSIGNED NULL, source_presence VARCHAR(16) NOT NULL DEFAULT 'unknown',
       empty_reason VARCHAR(24) NULL, checked_at DATETIME(6) NULL,
       error VARCHAR(64) NULL, job_id CHAR(32) NULL, KEY ref_state_queue(state,paper_id))""",
    """CREATE TABLE cnki_reference_snapshots (
       paper_id BIGINT UNSIGNED NOT NULL, version CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       source VARCHAR(32) NOT NULL, state VARCHAR(24) NOT NULL, total INT UNSIGNED NOT NULL,
       expected_total INT UNSIGNED NULL, fetched_at DATETIME(6) NOT NULL,
       digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       path VARCHAR(512) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       PRIMARY KEY(paper_id,version))""",
    """CREATE TABLE cnki_references (
       paper_id BIGINT UNSIGNED NOT NULL, version CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
       ordinal INT UNSIGNED NOT NULL, target_kind VARCHAR(24) NOT NULL DEFAULT 'scholar',
       target_id VARCHAR(96) CHARACTER SET ascii COLLATE ascii_bin NULL,
       ref_doi VARCHAR(160) NULL, ref_arxiv_id VARCHAR(64) NULL, ref_cnki_key VARCHAR(96) NULL,
       data LONGTEXT NOT NULL CHECK (JSON_VALID(data)), PRIMARY KEY(paper_id,version,ordinal),
       KEY ref_target_idx(target_kind,target_id,paper_id), KEY ref_doi_idx(ref_doi))""",
])


def connection(options, *, database=True):
    keys = ('host', 'port', 'user', 'password', 'unix_socket') + (('database',) if database else ())
    return pymysql.connect(**{k: options[k] for k in keys if k in options},
                           charset='utf8mb4', cursorclass=pymysql.cursors.DictCursor,
                           connect_timeout=10, read_timeout=60, write_timeout=60, autocommit=False)


def ddl_digest():
    return hashlib.sha256('\n'.join(DDL).encode()).hexdigest()


def tables(db):
    with db.cursor() as cur:
        cur.execute('SHOW TABLES')
        return {next(iter(row.values())) for row in cur.fetchall()}


def inspect(db, expected_id):
    required = {re.search(r'CREATE TABLE (\w+)', sql)[1] for sql in DDL}
    present = tables(db)
    issues = []
    if required - present:
        return {'status': 'incompatible', 'issues': ['missing_cnki_tables'],
                'missing_tables': sorted(required - present)}
    with db.cursor() as cur:
        cur.execute('SELECT * FROM cnki_identity')
        identities = cur.fetchall()
        if len(identities) != 1:
            issues.append('invalid_identity_count')
            identity = {}
        else:
            identity = identities[0]
        if (identity.get('application') not in ACCEPTED_APPLICATIONS or identity.get('instance_id') != expected_id
                or identity.get('schema_version') != VERSION or identity.get('singleton') != 1):
            issues.append('database_identity_mismatch')
        cur.execute('SELECT version,ddl_sha256 FROM cnki_migrations ORDER BY version')
        if cur.fetchall() != [{'version': VERSION, 'ddl_sha256': ddl_digest()}]:
            issues.append('migration_mismatch')
        cur.execute('SELECT TABLE_NAME,ENGINE,TABLE_COLLATION FROM information_schema.TABLES '
                    'WHERE TABLE_SCHEMA=DATABASE()')
        if any(row['ENGINE'] != 'InnoDB' or not (row['TABLE_COLLATION'] or '').startswith('utf8mb4')
               for row in cur.fetchall() if row['TABLE_NAME'] in required):
            issues.append('storage_contract_mismatch')
        cur.execute('SELECT value FROM sync_state WHERE name=%s', ('schema_contract',))
        row = cur.fetchone()
        if not row:
            issues.append('missing_schema_contract')
        else:
            contract = json.loads(row['value'])
            for table in sorted(required):
                cur.execute('SHOW CREATE TABLE ' + table)
                definition = re.sub(r' AUTO_INCREMENT=\d+', '', cur.fetchone()['Create Table'])
                if hashlib.sha256(definition.encode()).hexdigest() != contract.get(table):
                    issues.append('table_contract_changed:' + table)
    db.rollback()
    return {'status': 'ready' if not issues else 'incompatible', 'issues': issues,
            'identity': identity, 'schema_version': VERSION}


def initialize(db):
    if tables(db):
        raise ValueError('Refusing to initialize a nonempty database')
    with db.cursor() as cur:
        for statement in DDL:
            cur.execute(statement + ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci')
        identity = str(uuid.uuid4())
        cur.execute('INSERT INTO cnki_identity VALUES (1,%s,%s,%s)', (APPLICATION, identity, VERSION))
        cur.execute('INSERT INTO cnki_migrations(version,ddl_sha256) VALUES (%s,%s)',
                    (VERSION, ddl_digest()))
        contract = {}
        for table in sorted(tables(db)):
            cur.execute('SHOW CREATE TABLE ' + table)
            definition = re.sub(r' AUTO_INCREMENT=\d+', '', cur.fetchone()['Create Table'])
            contract[table] = hashlib.sha256(definition.encode()).hexdigest()
        cur.execute('INSERT INTO sync_state(name,value) VALUES (%s,%s)',
                    ('schema_contract', json.dumps(contract)))
    db.commit()
    return identity


SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS paper_aliases (
    alias_kind TEXT NOT NULL, alias_value TEXT NOT NULL, paper_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(alias_kind,alias_value));
CREATE INDEX IF NOT EXISTS alias_paper_idx ON paper_aliases(paper_id);
CREATE TABLE IF NOT EXISTS manifests (
    path TEXT PRIMARY KEY, shard_id TEXT NOT NULL, sha256 TEXT NOT NULL, digest TEXT NOT NULL,
    record_count INTEGER NOT NULL, coverage_status TEXT NOT NULL, expected_total INTEGER,
    synced_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS paper_files (
    path TEXT NOT NULL, paper_id INTEGER NOT NULL, ordinal INTEGER NOT NULL, PRIMARY KEY(path,paper_id));
CREATE INDEX IF NOT EXISTS file_lookup_by_paper ON paper_files(paper_id,path);
CREATE VIEW IF NOT EXISTS shard_manifests AS SELECT * FROM manifests;
CREATE TABLE IF NOT EXISTS observations (
    paper_id INTEGER NOT NULL, source TEXT NOT NULL, raw_hash TEXT NOT NULL,
    raw_ref TEXT NOT NULL, batch_id TEXT NOT NULL, accepted INTEGER NOT NULL,
    observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(paper_id,source,raw_hash));
"""

SQLITE_NATIVE_COLUMNS = {
    'quote_count': 'INTEGER',
    'download_count': 'INTEGER',
    'pcsi': 'REAL',
    'is_excellent': 'INTEGER NOT NULL DEFAULT 0',
    'is_highly_cited': 'INTEGER NOT NULL DEFAULT 0',
    'is_hot': 'INTEGER NOT NULL DEFAULT 0',
    'is_online_first': 'INTEGER NOT NULL DEFAULT 0',
    'has_fund': 'INTEGER NOT NULL DEFAULT 0',
    'fund_level': 'TEXT',
    'album': 'TEXT',
    'special_topic': 'TEXT',
    'sub_topic': 'TEXT',
    'degree_type': 'TEXT',
    'publish_date': 'TEXT',
    'page_count': 'INTEGER',
    'file_size_kb': 'INTEGER',
}

SQLITE_DOCUMENT_COLUMNS = {
    'kns_filename': 'TEXT', 'unit_code': 'TEXT', 'issue_code': 'TEXT',
    'dedup_fingerprint': "TEXT NOT NULL DEFAULT ''",
    'abstract_state': "TEXT NOT NULL DEFAULT 'pending'",
    'keywords_state': "TEXT NOT NULL DEFAULT 'pending'",
    'source': "TEXT NOT NULL DEFAULT ''", 'raw_hash': "TEXT NOT NULL DEFAULT ''",
    'raw_ref': "TEXT NOT NULL DEFAULT ''", 'batch_id': "TEXT NOT NULL DEFAULT ''",
    'normalizer_version': "TEXT NOT NULL DEFAULT ''", 'revision_count': 'INTEGER NOT NULL DEFAULT 0',
    'index_dirty': 'INTEGER NOT NULL DEFAULT 1', 'shard_dirty': 'INTEGER NOT NULL DEFAULT 0',
    **SQLITE_NATIVE_COLUMNS,
}


SQLITE_DDL += """
CREATE TABLE IF NOT EXISTS cnki_reference_state (
    paper_id INTEGER PRIMARY KEY, state TEXT NOT NULL, version TEXT, source TEXT,
    total INTEGER NOT NULL DEFAULT 0, expected_total INTEGER,
    source_presence TEXT NOT NULL DEFAULT 'unknown', empty_reason TEXT, checked_at TEXT,
    error TEXT, job_id TEXT);
CREATE INDEX IF NOT EXISTS ref_state_queue ON cnki_reference_state(state,paper_id);
CREATE TABLE IF NOT EXISTS cnki_reference_snapshots (
    paper_id INTEGER NOT NULL, version TEXT NOT NULL, source TEXT NOT NULL, state TEXT NOT NULL,
    total INTEGER NOT NULL, expected_total INTEGER, fetched_at TEXT NOT NULL,
    digest TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY(paper_id,version));
CREATE TABLE IF NOT EXISTS cnki_references (
    paper_id INTEGER NOT NULL, version TEXT NOT NULL, ordinal INTEGER NOT NULL,
    target_kind TEXT NOT NULL DEFAULT 'scholar', target_id TEXT, ref_doi TEXT,
    ref_arxiv_id TEXT, ref_cnki_key TEXT, data TEXT NOT NULL, PRIMARY KEY(paper_id,version,ordinal));
CREATE INDEX IF NOT EXISTS ref_target_idx ON cnki_references(target_kind,target_id,paper_id);
CREATE INDEX IF NOT EXISTS ref_doi_idx ON cnki_references(ref_doi);
CREATE VIEW IF NOT EXISTS reference_state AS SELECT * FROM cnki_reference_state;
CREATE VIEW IF NOT EXISTS reference_snapshots AS SELECT * FROM cnki_reference_snapshots;
CREATE VIEW IF NOT EXISTS reference_items AS SELECT * FROM cnki_references;
CREATE TABLE IF NOT EXISTS paper_advisors (
    paper_id INTEGER NOT NULL, advisor_name TEXT NOT NULL, advisor_order INTEGER NOT NULL,
    institution TEXT, unit_code TEXT, major TEXT, degree TEXT NOT NULL, degree_year INTEGER,
    PRIMARY KEY(paper_id,advisor_order));
CREATE INDEX IF NOT EXISTS advisor_institution_year ON paper_advisors(institution,advisor_name,degree_year,degree,paper_id);
CREATE INDEX IF NOT EXISTS advisor_name_year ON paper_advisors(advisor_name,institution,degree_year,paper_id);
CREATE INDEX IF NOT EXISTS advisor_unit_year ON paper_advisors(unit_code,advisor_name,degree_year,paper_id);
CREATE INDEX IF NOT EXISTS docs_quote_count ON documents(quote_count DESC, degree_year DESC, id DESC);
CREATE INDEX IF NOT EXISTS docs_download_count ON documents(download_count DESC, degree_year DESC, id DESC);
CREATE INDEX IF NOT EXISTS docs_fund_level ON documents(fund_level, degree_year DESC, id DESC);
CREATE INDEX IF NOT EXISTS docs_special_topic ON documents(special_topic, degree_year DESC, id DESC);
"""

SQLITE_DDL += """
CREATE TABLE IF NOT EXISTS paper_institution_tiers (
    paper_id INTEGER NOT NULL, inst_key TEXT NOT NULL, tier_key TEXT NOT NULL,
    PRIMARY KEY(paper_id,tier_key));
CREATE INDEX IF NOT EXISTS idx_inst_tier ON paper_institution_tiers(tier_key,paper_id);
CREATE INDEX IF NOT EXISTS idx_inst_key ON paper_institution_tiers(inst_key,paper_id);
CREATE TABLE IF NOT EXISTS paper_ic_tracks (
    paper_id INTEGER NOT NULL, track_key TEXT NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 0, score INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(paper_id,track_key));
CREATE INDEX IF NOT EXISTS idx_ic_track ON paper_ic_tracks(track_key,paper_id);
"""

"""Private CNKI configuration, independent from IEEE and arXiv targets."""
import json
import subprocess
from pathlib import Path


def local_path(path):
    path = Path(path).expanduser().resolve()
    probe = path
    while not probe.exists():
        probe = probe.parent
    fs = subprocess.run(['findmnt', '-n', '-o', 'FSTYPE', '-T', str(probe)],
                        capture_output=True, text=True, check=True).stdout.strip()
    if fs in ('nfs', 'nfs4', 'cifs', 'smb3'):
        raise ValueError('State and index must be on local storage')
    return path


PROTECTED_DATABASES = ('cirdc', 'cirdc_arxiv', 'siftra', 'siftra_arxiv')


def load(path, *, database=False):
    from siftra.profiles import private_path
    path = Path(path).expanduser().resolve()
    private_path(path)
    config = json.loads(path.read_text(encoding='utf-8'))
    config['_path'] = str(path)
    for key in ('state_dir', 'index_path'):
        if key in config:
            config[key] = str(local_path(config[key]))
    if database:
        db = config.get('mysql') or {}
        if not db.get('database') or db['database'] in PROTECTED_DATABASES or not config.get('database_id'):
            raise ValueError('An independently pinned CNKI MySQL database is required')
    if not 1 <= int(config.get('batch_size', 250)) <= 1000:
        raise ValueError('batch_size must be between 1 and 1000')
    return config

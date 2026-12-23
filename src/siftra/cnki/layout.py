"""Stable metadata directory and evidence locators for CNKI dissertations."""
import json
import os
from pathlib import Path


def metadata_root(config):
    root = Path(config['raw_root']).resolve()
    path = (root / config.get('metadata_directory', 'metadata')).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError('Metadata directory must stay within the dataset root')
    return path


def evidence_root(config):
    return metadata_root(config) / '.evidence'


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name('.' + path.name + '.part')
    data = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True).encode('utf-8')
    with tmp.open('wb') as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)

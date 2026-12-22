"""Atomically publish normalized CNKI dissertation metadata to metadata/papers.jsonl."""
import hashlib
import json
import os
import time

from .layout import atomic_json, metadata_root
from .model import encode


def publish(store, job_id):
    root = metadata_root(store.config)
    root.mkdir(parents=True, exist_ok=True)
    target = root / 'papers.jsonl'
    temporary = root / f'.papers.jsonl.{job_id}.part'
    pending = root / f'.manifest.{job_id}.pending.json'
    started = time.time()
    with store.transaction():
        store.query("UPDATE jobs SET status='running',records=0,checkpoint='{}' WHERE id=%s", (job_id,))
    count = last_id = deleted = 0
    digest = hashlib.sha256()
    try:
        with temporary.open('wb') as out:
            while True:
                rows = store.query('SELECT id,document,deleted FROM papers WHERE id>%s ORDER BY id LIMIT %s',
                                   (last_id, int(store.config.get('batch_size', 250))))
                if not rows:
                    break
                for row in rows:
                    doc = json.loads(row['document'])
                    record = {'schema_version': 1, 'paper_id': row['id'], **doc, 'deleted': bool(row['deleted'])}
                    line = (encode(record) + '\n').encode('utf-8')
                    out.write(line)
                    digest.update(line)
                    count += 1
                    deleted += bool(row['deleted'])
                last_id = rows[-1]['id']
                with store.transaction():
                    store.checkpoint(job_id, {'last_id': last_id}, len(rows))
            out.flush()
            os.fsync(out.fileno())
        manifest = {
            'schema_version': 1, 'file': target.name, 'format': 'jsonl', 'status': 'available',
            'records': count, 'deleted_records': deleted, 'sha256': digest.hexdigest(),
            'bytes': temporary.stat().st_size, 'database_id': store.config['database_id'],
            'job_id': job_id, 'generated_at': time.time(), 'seconds': round(time.time() - started, 3),
        }
        atomic_json(pending, manifest)
        os.replace(temporary, target)
        os.replace(pending, root / 'manifest.json')
    except BaseException as exc:
        try:
            with store.transaction():
                store.query("UPDATE jobs SET status='failed',completed_at=CURRENT_TIMESTAMP WHERE id=%s", (job_id,))
            store.error(job_id, 'metadata_export_failed', {'exception': type(exc).__name__})
        except Exception:
            pass
        raise
    finally:
        temporary.unlink(missing_ok=True)
        pending.unlink(missing_ok=True)
    with store.transaction():
        store.query("UPDATE jobs SET status='complete',completed_at=CURRENT_TIMESTAMP WHERE id=%s", (job_id,))
        store.set_state('metadata_export', {**manifest, 'path': str(target)})
    return manifest

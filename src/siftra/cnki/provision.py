"""Prepare private, reviewable SQL for an independent CNKI MySQL database."""
import argparse
import json
import os
import re
import secrets
from pathlib import Path

from siftra.profiles import save_private

PROTECTED_DATABASES = ('cirdc', 'cirdc_arxiv', 'siftra', 'siftra_arxiv')


def prepare(config_path, database, host, port, output):
    if not re.fullmatch(r'[a-z][a-z0-9_]{1,63}', database) or database in PROTECTED_DATABASES:
        raise ValueError('Choose an independent CNKI database name with a safe SQL identifier')
    config_path = Path(config_path).resolve()
    config = json.loads(config_path.read_text(encoding='utf-8'))
    if config.get('mysql'):
        raise ValueError('Private database configuration already exists; refusing to replace credentials')
    suffix = secrets.token_hex(4)
    runtime = {'host': host, 'port': port, 'database': database,
               'user': 'cnki_' + suffix, 'password': secrets.token_urlsafe(32)}
    owner = {**runtime, 'user': 'cnki_owner_' + suffix, 'password': secrets.token_urlsafe(32)}
    reader = {**runtime, 'user': 'cnki_reader_' + suffix, 'password': secrets.token_urlsafe(32)}
    owner_path = config_path.with_name(config_path.stem + '-owner.json')
    reader_path = config_path.with_name(config_path.stem + '-reader.json')
    statements = [
        f'CREATE DATABASE `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;',
        f"CREATE USER '{owner['user']}'@'localhost' IDENTIFIED BY '{owner['password']}';",
        f"CREATE USER '{runtime['user']}'@'localhost' IDENTIFIED BY '{runtime['password']}';",
        f"CREATE USER '{reader['user']}'@'localhost' IDENTIFIED BY '{reader['password']}';",
        f"GRANT SELECT,INSERT,UPDATE,DELETE,CREATE,ALTER,INDEX,REFERENCES ON `{database}`.* "
        f"TO '{owner['user']}'@'localhost';",
        f"GRANT SELECT,INSERT,UPDATE,DELETE ON `{database}`.* TO '{runtime['user']}'@'localhost';",
        f"GRANT SELECT ON `{database}`.* TO '{reader['user']}'@'localhost';",
    ]
    sql = Path(output)
    sql.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(sql, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as out:
        out.write('\n'.join(statements) + '\n')
    save_private(owner_path, {**config, 'mysql': owner})
    save_private(reader_path, {**config, 'mysql': reader})
    save_private(config_path, {**config, 'mysql': runtime}, overwrite=True)
    return {
        'status': 'prepared_not_executed',
        'sql': str(sql),
        'owner_profile': str(owner_path),
        'runtime_profile': str(config_path),
        'reader_profile': str(reader_path),
        'database': database,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--database', required=True)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', default=3306, type=int)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.config, args.database, args.host, args.port, args.output), indent=2))


if __name__ == '__main__':
    main()

import json
from dataclasses import dataclass, field
from pathlib import Path
from .compat import compat_path, env_get


@dataclass
class Config:
    data_root: Path
    state_dir: Path
    mysql: dict = field(default_factory=dict, repr=False)
    interval: float = 1.0
    connect_timeout: int = 5
    read_timeout: int = 30
    retries: int = 3
    web: dict = field(default_factory=dict, repr=False)

    @classmethod
    def load(cls, filename=None):
        configured = filename or env_get('SIFTRA_CONFIG', 'CIRDC_CONFIG')
        path = (Path(configured) if configured else
                compat_path(Path.home() / '.config/siftra/config.json', Path.home() / '.config/cirdc/config.json'))
        values = json.loads(path.read_text()) if path.exists() else {}
        web = values.get('web', {})
        if not isinstance(web, dict):
            raise ValueError('Website configuration must be an object')
        root = values.get('data_root', env_get('SIFTRA_DATA_ROOT', 'CIRDC_DATA_ROOT'))
        if not root:
            here = Path.cwd()
            root = next((p for p in [here, *here.parents] if (p / 'publicationInfo').is_dir()), here)
        db = values.get('mysql', {})
        for name in ['host', 'port', 'database', 'user', 'password']:
            value = env_get('SIFTRA_MYSQL_' + name.upper(), 'CIRDC_MYSQL_' + name.upper())
            if value is not None:
                db[name] = int(value) if name == 'port' else value
        state_value = values.get('state_dir')
        state_path = (Path(state_value).expanduser() if state_value else
                      compat_path(Path.home() / '.local/state/siftra', Path.home() / '.local/state/cirdc'))
        return cls(Path(root).expanduser().resolve(),
                   state_path, db,
                   max(1.0, float(values.get('interval', 1))),
                   int(values.get('connect_timeout', 5)), int(values.get('read_timeout', 30)),
                   max(1, min(3, int(values.get('retries', 3)))), web=web)

    def destination(self, relative):
        path = (self.data_root / relative).resolve()
        if not path.is_relative_to(self.data_root) or path == self.data_root:
            raise ValueError('Destination must stay inside the data root')
        return path

    def public(self):
        return {'data_root': str(self.data_root), 'state_dir': str(self.state_dir),
                'database_configured': bool(self.mysql.get('user')), 'interval': self.interval,
                'connect_timeout': self.connect_timeout, 'read_timeout': self.read_timeout,
                'retries': self.retries}

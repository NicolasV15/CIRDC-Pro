"""Serve the maintained Skill as readable documents, also in installed wheels."""
import json
from pathlib import Path
from ..compat import env_get

SKILL_PATH = '/api/agent/v1/skills/siftra-research'
LEGACY_SKILL_PATH = '/api/agent/v1/skills/cirdc-research'


def is_guidance_unavailable():
    return str(env_get('SIFTRA_AGENT_SKILL_UNAVAILABLE', 'CIRDC_AGENT_SKILL_UNAVAILABLE', '')).lower() in (
        '1', 'true', 'yes',
    )


def guidance_root():
    for base in [Path(__file__).parent / 'agent_instructions',
                 Path(__file__).resolve().parents[3] / '.agents/skills/siftra-research']:
        if (base / 'version.json').is_file():
            return base
    raise FileNotFoundError('Research guidance is not packaged')


FILES = (*json.loads((guidance_root() / 'version.json').read_text())['files'], 'version.json')
LEGACY_FILES = tuple('scripts/cirdc_client.py' if item == 'scripts/siftra_client.py' else item for item in FILES)


def read_guidance(name='SKILL.md'):
    if is_guidance_unavailable():
        raise FileNotFoundError('Research guidance is unavailable')
    if name not in FILES:
        raise ValueError('Unknown research guide')
    return (guidance_root() / name).read_text(encoding='utf-8')


def read_legacy_guidance(name='SKILL.md'):
    if is_guidance_unavailable():
        raise FileNotFoundError('Research guidance is unavailable')
    if name not in LEGACY_FILES:
        raise ValueError('Unknown research guide')
    root = guidance_root()
    if name == 'scripts/cirdc_client.py':
        return (root / 'scripts/siftra_client.py').read_text(encoding='utf-8')
    if name == 'version.json':
        manifest = json.loads((root / 'version.json').read_text(encoding='utf-8'))
        manifest['name'] = 'cirdc-research'
        files = manifest.get('files')
        if isinstance(files, dict):
            manifest['files'] = {
                ('scripts/cirdc_client.py' if key == 'scripts/siftra_client.py' else key): val
                for key, val in files.items()
            }
        return json.dumps(manifest, ensure_ascii=False, indent=2) + '\n'
    return (root / name).read_text(encoding='utf-8')

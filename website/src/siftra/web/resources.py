"""Explicitly enabled, locally installed providers for related reading resources."""
import hashlib
import json
from importlib.metadata import entry_points
from ..compat import env_get, iter_entry_points


class ResourceProviders:
    def __init__(self, config, interface='reader'):
        self.providers = []
        self.interface = interface
        primary_var = 'SIFTRA_WEB_RESOURCE_PROVIDERS' if interface == 'reader' else 'SIFTRA_WEB_ADMIN_RESOURCE_PROVIDERS'
        legacy_var = 'CIRDC_WEB_RESOURCE_PROVIDERS' if interface == 'reader' else 'CIRDC_WEB_ADMIN_RESOURCE_PROVIDERS'
        names = [n.strip() for n in env_get(primary_var, legacy_var, '').split(',') if n.strip()]
        if not names:
            return
        registered = {}
        for item in iter_entry_points('siftra.web_resources', 'cirdc.web_resources', entry_points_fn=entry_points):
            registered.setdefault(item.name, []).append(item)
        for name in dict.fromkeys(names):
            entries = registered.get(name, [])
            if len(entries) != 1:
                raise RuntimeError('An enabled reading-resource provider is missing or ambiguous')
            self.providers.append(entries[0].load()(config))

    def routes(self):
        if getattr(self, 'interface', 'reader') != 'reader':
            return []
        return [route for provider in self.providers for route in provider.routes()]

    def request_policy(self, request):
        if getattr(self, 'interface', 'reader') != 'reader':
            return None
        for provider in self.providers:
            method = getattr(provider, 'request_policy', None)
            if method:
                value = method(request)
                if value is not None:
                    return value
        return None

    def search_demotions(self):
        """Combine optional metadata ordering policies into one cache revision."""
        revisions, demoted = [], set()
        for index, provider in enumerate(self.providers):
            try:
                method = getattr(provider, 'search_demotions', None)
                if not callable(method):
                    continue
                token, numbers = method()
                if not isinstance(token, str) or not isinstance(numbers, frozenset):
                    continue
                if not all(isinstance(number, str) for number in numbers):
                    continue
            except Exception:
                continue
            revisions.append((index, token))
            demoted.update(numbers)
        token = hashlib.sha256(json.dumps(revisions).encode()).hexdigest() if revisions else ''
        return token, frozenset(demoted)

    def attach(self, items):
        if not self.providers:
            return
        numbers = [str(item['number']) for item in items]
        for item in items:
            item['resources'] = []
        for provider in self.providers:
            try:
                links = provider.links(numbers)
            except Exception:
                for item in items:
                    item['resource_notice'] = '关联资料暂时不可用，请稍后重试。'
                continue
            for item in items:
                item['resources'].extend(links.get(str(item['number']), []))

    def settings(self):
        return [provider.describe_settings() for provider in self.providers
                if callable(getattr(provider, 'describe_settings', None))]

    def configure(self, identifier, values):
        for provider in self.providers:
            if getattr(provider, 'identifier', None) == identifier and callable(getattr(provider, 'configure', None)):
                return provider.configure(values)
        raise ValueError('Unknown configurable resource provider')

    def coverage(self):
        """Optional provider statistics; never expose provider configuration."""
        result = []
        fields = {'id', 'label', 'label_i18n', 'numerator', 'denominator', 'status', 'sampled_at', 'note', 'note_i18n', 'institution_not_licensed'}
        for provider in self.providers:
            method = getattr(provider, 'coverage', None)
            if not callable(method):
                continue
            try:
                value = method()
                if not isinstance(value, dict):
                    raise TypeError('Invalid resource statistic')
                item = {key: value[key] for key in fields if key in value}
                item.setdefault('id', getattr(provider, 'identifier', 'resources'))
            except Exception:
                item = {'id': getattr(provider, 'identifier', 'resources'), 'status': 'unavailable',
                        'numerator': None, 'label': '阅读资料覆盖率',
                        'label_i18n': {'zh': '阅读资料覆盖率', 'en': 'Reading coverage'}}
            result.append(item)
        return result

    def agent_provider(self, resource):
        """Optional public resource protocol. Never discovers or installs plugins."""
        matches = []
        for provider in self.providers:
            capabilities = getattr(provider, 'agent_capabilities', None)
            if callable(capabilities) and capabilities().get(resource):
                matches.append(provider)
        if len(matches) > 1:
            raise RuntimeError('Ambiguous Agent resource provider')
        return matches[0] if matches else None

"""Redacted diagnostics in the existing administrator audit history."""
import json
import logging
import re
import traceback


def redacted_exception(error):
    value = ''.join(traceback.format_exception(type(error), error, error.__traceback__))
    value = re.sub(r'(?i)\b(?:https?|socks5?)://[^\s\]\)\'\"]+', '[url]', value)
    value = re.sub(r'''(?ix)(?:authorization|cookie|password|passwd|token|secret|api[_-]?key|host|server|user|username|account)\s*[:=]\s*(?:"[^"\n]*"|'[^'\n]*'|[^\n,;]+)''', '[private value]', value)
    value = re.sub(r'(?<!\w)(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?|\b[0-9a-fA-F]*:[0-9a-fA-F:]+:[0-9a-fA-F:]*\b', '[address]', value)
    value = re.sub(r'(?:[A-Za-z]:[\\/]|/)[^\s\'\"<>]+', '[path]', value)
    value = re.sub(r'\b[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|edu|internal|local|lan)\b', '[host]', value)
    return value[-6000:]


def record_error(error, **context):
    from .auth import audit_record
    value = {**context, 'error': getattr(error, 'code', 'resource_service_unavailable'),
             'exception': redacted_exception(error)}
    try:
        audit_record('resource-api', 'resource_api_error', context.get('request_id') or context.get('id') or '', json.dumps(value))
    except Exception:
        logging.getLogger('siftra.agent').warning('resource_api_audit_unavailable')
    logging.getLogger('siftra.agent').warning('resource_api_error %s', json.dumps(value))


def diagnostics():
    from .auth import audit_list
    from .agent_requests import RequestStore
    events = audit_list('resource-api', limit=100)
    for event in events:
        event['detail'] = json.loads(event['detail'])
    store = RequestStore()
    receipts = store.recent(limit=100)
    return {'events': events, 'requests': receipts}

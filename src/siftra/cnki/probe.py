"""Polite, fail-closed CNKI metadata endpoint probe. Never bypasses CAPTCHA or WAF."""
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests

DEFAULT_TARGETS = (
    ('kns_search', 'GET', 'https://kns.cnki.net/kns8s/defaultresult/index'),
    ('wap_dissertation', 'GET', 'https://wap.cnki.net/touch/web/Dissertation/Search?kw=%E9%9B%86%E6%88%90%E7%94%B5%E8%B7%AF'),
    ('cnki_space_list', 'POST', 'https://search.cnki.com.cn/Search/ListResult'),
)

CAPTCHA_MARKERS = ('/verify/', '/touch/verify', 'captchatype', 'blockpuzzle', '安全验证')


def classify_response(status_code, final_url, body_prefix):
    url_low = (final_url or '').lower()
    body_low = (body_prefix or '').lower()
    if any(marker in url_low or marker in body_low for marker in CAPTCHA_MARKERS):
        return 'captcha_required'
    if status_code in (401, 403, 418, 420, 429):
        return 'access_restricted'
    if status_code == 404:
        return 'not_found'
    if status_code != 200:
        return 'source_error'
    return 'reachable'


def probe_endpoints(*, interval_seconds=2.0, timeout=12, session=None):
    """Run one bounded, polite probe against public CNKI endpoints without bypassing any gate."""
    spacing = max(2.0, float(interval_seconds))
    client = session or requests.Session()
    client.trust_env = False
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                      '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    }
    results = []
    for idx, (name, method, url) in enumerate(DEFAULT_TARGETS):
        if idx > 0:
            time.sleep(spacing)
        try:
            if method == 'POST':
                resp = client.post(
                    url,
                    headers={**headers, 'X-Requested-With': 'XMLHttpRequest',
                             'Referer': 'https://search.cnki.com.cn/Search/Result'},
                    data={'searchType': 'MulityTermsSearch', 'Content': '集成电路', 'Page': '1'},
                    timeout=timeout,
                    allow_redirects=True,
                )
            else:
                resp = client.get(url, headers=headers, timeout=timeout, allow_redirects=True)
            snippet = resp.text[:1024]
            final_parsed = urlsplit(resp.url)
            final_sanitized = f'{final_parsed.scheme}://{final_parsed.netloc}{final_parsed.path}'
            outcome = classify_response(resp.status_code, resp.url, snippet)
            results.append({
                'target': name,
                'method': method,
                'http_status': resp.status_code,
                'final_location': final_sanitized,
                'content_bytes': len(resp.content),
                'outcome': outcome,
            })
        except requests.RequestException as exc:
            results.append({
                'target': name,
                'method': method,
                'outcome': 'network_error',
                'error_type': type(exc).__name__,
            })
    reachable = any(item['outcome'] == 'reachable' for item in results)
    return {
        'checked_at': datetime.now(timezone.utc).isoformat(),
        'direct_http_available': reachable,
        'recommended_ingestion': 'export_import' if not reachable else 'export_import_or_polite_fetch',
        'results': results,
    }

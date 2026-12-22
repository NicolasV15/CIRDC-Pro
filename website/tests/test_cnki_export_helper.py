import importlib.util
import io
import json
import random
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'tools' / 'cnki_export_helper.py'
spec = importlib.util.spec_from_file_location('cnki_export_helper', SCRIPT)
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)

SHARD = {
    'shard_id': 'CDFD/CLC/TN43/2025',
    'kns_query_hint': "CLC='TN43*' AND YE=2025",
    'db_filter_hint': '博士论文库 (CDFD)',
    'next_range_hint': '1-500',
    'suggested_filename_prefix': 'CDFD_TN43_2025_1-500_of_TOTAL.xml',
}
SIGNALS = [
    {'url': 'https://example.invalid/verify'}, {'url': 'https://example.invalid/CAPTCHA'},
    {'url': 'https://example.invalid/VERIFYCODE'}, {'url': 'https://example.invalid/passport'},
    {'url': 'https://example.invalid/LOGIN'}, {'title': 'CAPTCHA'}, {'body_text': '滑块'},
    {'title': '安全验证'}, {'body_text': '人机验证'}, {'body_text': '请完成验证'},
    {'title': 'Verify'}, {'title': 'LOGIN'}, {'body_text': '账号登录'},
    {'status_code': 403}, {'status_code': 429},
]


class Page:
    def __init__(self, **signals):
        self.url = signals.get('url', 'https://example.invalid/search')
        self.title_text = signals.get('title', '知网专业检索')
        self.body = signals.get('body_text', '检索结果 · 导出')
        self.last_status = signals.get('status_code')
        self.frame_urls = []
        self.actions = []

    def title(self):
        return self.title_text

    def body_text(self):
        return self.body

    def fill(self, selector, query):
        self.actions.append(('fill', query))

    def click(self, selector):
        self.actions.append(('click', '检索'))


@pytest.mark.parametrize('signals', SIGNALS)
def test_challenge_bells_and_immediately_stops_every_trigger(signals):
    reason = helper.detect_human_challenge(**signals)
    assert reason
    if 'status_code' in signals:
        assert reason == f'http_{signals["status_code"]}'
    page = Page(**signals)
    output, calls, delays = io.StringIO(), [], []

    def stop():
        calls.append('input')
        assert page.actions == []
        assert '\a' in output.getvalue()
        return 'q'

    result = helper.step_shard(SHARD, page, sleep_fn=delays.append, out=output, input_fn=stop)
    assert result == {'status': 'aborted', 'reason': reason, 'shard_id': SHARD['shard_id']}
    assert calls == ['input']
    assert page.actions == delays == []
    assert '人工接管' in output.getvalue() and '手动完成' in output.getvalue()


def test_normal_page_is_clean():
    assert helper.detect_human_challenge(url='https://example.invalid/search',
                                         title='知网专业检索', body_text='检索结果 · 导出', status_code=200) is None


def test_resume_inspects_again_and_never_acts_while_challenge_remains():
    page = Page(body_text='请完成验证')
    output, delays, prompts, steps = io.StringIO(), [], [], []

    def resume():
        assert not page.actions
        prompts.append(page.body)
        if len(prompts) == 2:
            page.body = '检索结果'
        return ''

    result = helper.step_shard(SHARD, page, sleep_fn=delays.append, rng=random.Random(7),
                               out=output, input_fn=resume, on_action=steps.append)
    assert result['status'] == 'searched'
    assert prompts == ['请完成验证', '请完成验证']
    assert output.getvalue().count('\a') == 2
    assert page.actions == [('fill', SHARD['kns_query_hint']), ('click', '检索')]
    assert steps == ['fill_query', 'submit_query']
    assert len(delays) == 2 and all(8 <= delay <= 15 for delay in delays)


def test_new_challenge_during_jitter_stops_before_next_action():
    page, delays, output = Page(), [], io.StringIO()

    def sleep(delay):
        delays.append(delay)
        if len(delays) == 2:
            page.last_status = 429

    result = helper.step_shard(SHARD, page, sleep_fn=sleep, out=output, input_fn=lambda: 'q')
    assert result['reason'] == 'http_429'
    assert page.actions == [('fill', SHARD['kns_query_hint'])]
    assert '\a' in output.getvalue()


def test_challenge_in_child_frame_or_after_submit_stops_export():
    page = Page()
    page.frame_urls = ['https://example.invalid/passport']
    assert helper.step_shard(SHARD, page, out=io.StringIO(), input_fn=lambda: 'q')['reason'] == 'url:passport'
    assert page.actions == []

    class ExportPage(Page):
        def click(self, selector):
            super().click(selector)
            self.last_status = 403

        def export_batch(self, shard):
            pytest.fail('A blocked page must never proceed to the export step')

    page = ExportPage()
    result = helper.step_shard(SHARD, page, sleep_fn=lambda _: None, out=io.StringIO(), input_fn=lambda: 'q')
    assert result == {'status': 'aborted', 'reason': 'http_403', 'shard_id': SHARD['shard_id']}


@pytest.mark.parametrize('reply', ['q', 'QUIT', 'exit', EOFError, KeyboardInterrupt])
def test_human_takeover_abort_options(reply):
    def answer():
        if isinstance(reply, type):
            raise reply()
        return reply

    assert not helper.pause_for_human_takeover('fixture', out=io.StringIO(), input_fn=answer)


def test_random_jitter_stays_within_eight_to_fifteen_seconds():
    random_source = random.Random(2)
    delays = [helper.compute_polite_delay(rng=random_source) for _ in range(1000)]
    assert len(set(delays)) > 1
    assert all(8 <= delay <= 15 for delay in delays)
    assert helper.compute_polite_delay(8, 8) == 8


@pytest.mark.parametrize(('minimum', 'maximum'), [(7.99, 15), (12, 11), (8, 16), (float('nan'), 15)])
def test_bad_jitter_is_rejected(minimum, maximum):
    with pytest.raises(ValueError):
        helper.compute_polite_delay(minimum, maximum)


@pytest.mark.parametrize('envelope', [False, True])
def test_load_shards_list_and_envelope(tmp_path, envelope):
    path = tmp_path / 'ledger.json'
    path.write_text(json.dumps({'items': [SHARD]} if envelope else [SHARD]), encoding='utf-8')
    assert helper.load_shards(path) == [SHARD]


def test_dry_run_uses_stdlib_no_browser_and_respects_limit(tmp_path):
    path = tmp_path / 'ledger.json'
    path.write_text(json.dumps({'items': [dict(SHARD, status='complete'), SHARD, SHARD]}), encoding='utf-8')
    output = tmp_path / 'exports'
    result = subprocess.run([sys.executable, '-S', str(SCRIPT), '--shards-file', str(path),
                             '--max-shards', '1', '--dry-run', '--output-dir', str(output)],
                            capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == {'status': 'dry_run', 'items': [SHARD]}
    assert not output.exists()


def test_cdp_defaults_to_loopback_and_output_names_use_verified_ranges():
    for url in ('http://127.0.0.1:9222', 'http://localhost:9222', 'ws://[::1]:9222'):
        helper._validate_cdp(url, False)
    with pytest.raises(ValueError, match='--allow-remote-cdp'):
        helper._validate_cdp('http://example.invalid:9222', False)
    helper._validate_cdp('http://example.invalid:9222', True)
    for suffix in ('txt', 'xls', 'xlsx'):
        assert helper._batch_filename(SHARD, '1-35', '35', 'download.' + suffix) == 'CDFD_TN43_2025_1-35_of_35.' + suffix
    with pytest.raises(ValueError):
        helper._batch_filename(SHARD, '1-500', '35', 'download.txt')
    with pytest.raises(ValueError):
        helper._batch_filename(SHARD, '1-35', '35', 'challenge.html')


def test_chrome_download_callback_saves_confirmed_batch_once(tmp_path, monkeypatch):
    class Download:
        suggested_filename = 'export.txt'

        def save_as(self, path):
            Path(path).write_bytes(b'fixture export')

    class BrowserPage:
        def __init__(self):
            self.events = {}

        def on(self, event, callback):
            # Browser adapters attach callback metadata to Python callables.
            getattr(callback, '__func__', callback).hook = event
            self.events[event] = callback

        def wait_for_timeout(self, timeout):
            self.events['download'](Download())

    replies = iter(['1-35', '35', '1-35', '35'])
    adapter = helper.ChromePage(BrowserPage(), tmp_path, out=io.StringIO(), input_fn=lambda: next(replies))
    monkeypatch.setattr(adapter, '_require_clean_page', lambda: None)
    name = adapter.export_batch(SHARD)
    assert name == 'CDFD_TN43_2025_1-35_of_35.txt'
    with pytest.raises(FileExistsError):
        adapter.export_batch(SHARD)
    assert list(tmp_path.iterdir()) == [tmp_path / name]
    assert (tmp_path / name).read_bytes() == b'fixture export'


def test_helper_has_no_automated_verification_or_private_deployment_literals():
    source = SCRIPT.read_text(encoding='utf-8')
    forbidden = ('drag_to', 'mouse.move', 'mouse.down', 'mouse.up', 'tesseract', 'stealth', '2captcha',
                 'anticaptcha', 'captcha_solver', 'ignore_https_errors', 'navigator.webdriver')
    assert all(pattern not in source.casefold() for pattern in forbidden)
    assert not re.search(r'/(?:projects|home|Users)/[^\s]+', source)
    assert not re.search(r'\b(?:10\.|172\.(?:1[6-9]|2\d|3[01])\.|192\.168\.)\d', source)

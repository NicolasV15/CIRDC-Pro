#!/usr/bin/env python3
"""Prepare CNKI searches and save operator-confirmed downloads from visible Chrome."""

import argparse
import ipaddress
import json
import math
import os
import random
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

MIN_JITTER_SECONDS = 8.0
MAX_JITTER_SECONDS = 15.0
URL_SIGNALS = ('/verify', 'captcha', 'verifycode', 'login', 'passport')
TEXT_SIGNALS = ('captcha', '滑块', '安全验证', '人机验证', '请完成验证', 'verify', 'login', '账号登录')
STOP_WORDS = {'q', 'quit', 'exit'}
EXPORT_EXTENSIONS = {'.xml', '.txt', '.jsonl', '.csv', '.xls', '.xlsx'}
QUERY_CONTROL = 'textarea#expertvalue, textarea[name="expertvalue"], textarea[placeholder*="检索式"]'
SEARCH_CONTROL = ('button:text-is("检索"), a:text-is("检索"), '
                  'input[type="button"][value="检索"], input[type="submit"][value="检索"]')
BATCH_NAME = re.compile(
    r'(?P<prefix>(?:CDFD|CMFD|CDMD|CJFD|CPFD)_[A-Za-z0-9._-]{1,72}_[0-9]{4})_'
    r'(?P<start>[0-9]{1,12})-(?P<end>[0-9]{1,12})_of_(?P<total>[0-9]{1,12}|TOTAL)\.xml'
)


def _validate_delays(min_delay, max_delay):
    if not (math.isfinite(min_delay) and math.isfinite(max_delay)
            and MIN_JITTER_SECONDS <= min_delay <= max_delay <= MAX_JITTER_SECONDS):
        raise ValueError('等待时间必须在 8–15 秒内，且最大值不得小于最小值。')


def compute_polite_delay(min_delay=MIN_JITTER_SECONDS, max_delay=MAX_JITTER_SECONDS, rng=None):
    _validate_delays(min_delay, max_delay)
    return (random if rng is None else rng).uniform(min_delay, max_delay)


def detect_human_challenge(*, url='', title='', body_text='', status_code=None):
    if status_code in (403, 429):
        return f'http_{status_code}'
    for signal in URL_SIGNALS:
        if signal in url.casefold():
            return f'url:{signal}'
    text = title.casefold() + '\n' + body_text.casefold()
    for signal in TEXT_SIGNALS:
        if signal in text:
            return f'page:{signal}'
    return None


def pause_for_human_takeover(reason, *, out=None, input_fn=input):
    out = sys.stderr if out is None else out
    print(f'\a需要人工接管（{reason}）。请在可见的 Chrome 窗口手动完成验证或登录。'
          '完成后按 Enter 重新检查，输入 q 停止。', file=out, flush=True)
    try:
        return input_fn().strip().casefold() not in STOP_WORDS
    except (EOFError, KeyboardInterrupt):
        return False


def _challenge(page):
    reason = detect_human_challenge(url=page.url, status_code=getattr(page, 'last_status', None))
    if reason:
        return reason
    for url in getattr(page, 'frame_urls', ()):
        reason = detect_human_challenge(url=url)
        if reason:
            return reason
    title, text = page.title(), page.body_text()
    return detect_human_challenge(url=page.url, title=title, body_text=text,
                                  status_code=getattr(page, 'last_status', None))


class BrowserChallenge(Exception):
    """A challenge interrupted a pre-action check or passive wait."""


def step_shard(shard, page, *, min_delay=MIN_JITTER_SECONDS, max_delay=MAX_JITTER_SECONDS,
               sleep_fn=time.sleep, rng=None, out=None, input_fn=input, on_action=None):
    """Run guarded steps on one shard using the visible page adapter."""
    _validate_delays(min_delay, max_delay)
    shard_id = shard.get('shard_id', '')

    def clear_challenge(reason):
        while reason:
            if not pause_for_human_takeover(reason, out=out, input_fn=input_fn):
                return reason
            acknowledge = getattr(page, 'acknowledge_challenge', None)
            if acknowledge:
                acknowledge()
            reason = _challenge(page)
        return None

    def aborted(reason):
        return {'status': 'aborted', 'reason': reason, 'shard_id': shard_id}

    reason = clear_challenge(_challenge(page))
    if reason:
        return aborted(reason)
    prepare = getattr(page, 'prepare_shard', None)
    if prepare and not prepare(shard):
        return aborted('operator_stopped')

    actions = [('fill_query', lambda: page.fill(QUERY_CONTROL, shard['kns_query_hint'])),
               ('submit_query', lambda: page.click(SEARCH_CONTROL))]
    if hasattr(page, 'export_batch'):
        actions.append(('export_batch', lambda: page.export_batch(shard)))

    result = {'shard_id': shard_id, 'status': 'searched'}
    for name, action in actions:
        while True:
            reason = clear_challenge(_challenge(page))
            if reason:
                return aborted(reason)
            try:
                sleep_fn(compute_polite_delay(min_delay, max_delay, rng))
                reason = clear_challenge(_challenge(page))
                if reason:
                    return aborted(reason)
                value = action()
            except BrowserChallenge as error:
                reason = clear_challenge(str(error))
                if reason:
                    return aborted(reason)
                continue
            except Exception:
                # An action might already have been sent. Never replay an ambiguous action.
                reason = _challenge(page)
                if reason:
                    return aborted(clear_challenge(reason) or reason)
                raise
            if on_action:
                on_action(name)
            reason = clear_challenge(_challenge(page))
            if reason:
                return aborted(reason)
            if name == 'export_batch':
                if value is None:
                    return aborted('operator_stopped')
                result = {'shard_id': shard_id, 'status': 'exported', 'filename': value}
            break
    return result


def load_shards(path):
    value = json.loads(Path(path).read_text(encoding='utf-8'))
    items = value.get('items') if isinstance(value, dict) else value
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError('分片文件必须是 JSON 对象列表，或包含 items 列表的对象。')
    return items


def _validate_cdp(url, allow_remote):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https', 'ws', 'wss') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('CDP 地址必须是无账号密码的 HTTP(S) 或 WS(S) URL。')
    host = parsed.hostname
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host.rstrip('.').lower() == 'localhost'
    if not loopback and not allow_remote:
        raise ValueError('CDP 默认只允许本机回环地址。远程连接需要 --allow-remote-cdp。')
    _ = parsed.port  # Reject an invalid port before connecting.


def _is_cnki(url):
    address = urlsplit(url)
    host = address.hostname or ''
    return address.scheme in ('http', 'https') and (host == 'cnki.net' or host.endswith('.cnki.net'))


def _batch_filename(shard, exported_range, total, suggested):
    match = BATCH_NAME.fullmatch(shard.get('suggested_filename_prefix') or '')
    span = re.fullmatch(r'([0-9]{1,12})-([0-9]{1,12})', exported_range)
    if not match or not span or not re.fullmatch(r'[0-9]{1,12}', total):
        raise ValueError('请使用有效的标准包名、导出区间和实际结果总数。')
    start, end = map(int, span.groups())
    count = int(total)
    if not (1 <= start <= end <= count and end - start < 500):
        raise ValueError('导出区间必须在实际结果总数内，每批最多 500 条。')
    extension = Path(suggested).suffix.lower()
    if extension not in EXPORT_EXTENSIONS:
        raise ValueError('请从 Chrome 导出 XML、TXT、JSONL 或 CSV 文件。')
    return f'{match["prefix"]}_{start}-{end}_of_{count}{extension}'


class ChromePage:
    def __init__(self, page, output_dir, *, out=None, input_fn=input):
        self.page = page
        self.output_dir = output_dir
        self.out = sys.stderr if out is None else out
        self.input = input_fn
        self.last_status = None
        self.downloads = []
        self.waiting_for_export = False
        page.on('response', self._response)
        page.on('download', lambda download: self.downloads.append(download))

    @property
    def url(self):
        return self.page.url

    @property
    def frame_urls(self):
        return (frame.url for frame in self.page.frames)

    def title(self):
        return self.page.title()

    def body_text(self):
        return self.page.locator('body').inner_text(timeout=1500)

    def _response(self, response):
        if response.status in (403, 429):
            self.last_status = response.status

    def acknowledge_challenge(self):
        self.last_status = None

    def prepare_shard(self, shard):
        print(f'{shard["shard_id"]} · {shard["db_filter_hint"]}。'
              '请打开该库的专业检索表单，按 Enter 开始，或输入 q 停止。', file=self.out, flush=True)
        try:
            return self.input().strip().casefold() not in STOP_WORDS
        except (EOFError, KeyboardInterrupt):
            return False

    def _require_clean_page(self):
        reason = _challenge(self)
        if reason:
            raise BrowserChallenge(reason)
        if not _is_cnki(self.url):
            raise ValueError('请在当前 Chrome 标签页打开知网专业检索。')

    def polite_sleep(self, seconds):
        # Yield to Playwright so a response or page challenge interrupts the delay.
        deadline = time.monotonic() + seconds
        while (remaining := deadline - time.monotonic()) > 0:
            self.page.wait_for_timeout(min(remaining, 0.25) * 1000)
            self._require_clean_page()

    def _control(self, selector):
        controls = [control for control in self.page.locator(selector).all() if control.is_visible()]
        self._require_clean_page()
        if len(controls) != 1:
            raise ValueError('专业检索控件无法唯一识别。请在当前标签页打开专业检索表单。')
        return controls[0]

    def fill(self, selector, value):
        self._require_clean_page()
        self._control(selector).fill(value, timeout=2000)

    def click(self, selector):
        self._require_clean_page()
        self._control(selector).click(timeout=2000)

    def export_batch(self, shard):
        self._require_clean_page()
        if not self.waiting_for_export:
            self.downloads.clear()
            self.waiting_for_export = True
            print(f'请在同一标签页核对 {shard["db_filter_hint"]}，选择目标区间并手动导出。'
                  '脚本将接收浏览器下载。', file=self.out, flush=True)
        deadline = time.monotonic() + 300
        while not self.downloads:
            if time.monotonic() >= deadline:
                raise TimeoutError('等待浏览器下载超过 5 分钟。')
            self.page.wait_for_timeout(250)
            self._require_clean_page()
        self._require_clean_page()
        download = self.downloads[0]
        match = BATCH_NAME.fullmatch(shard.get('suggested_filename_prefix') or '')
        if not match:
            raise ValueError('分片缺少有效的标准包名。')
        default_range = shard.get('next_range_hint') or f'{match["start"]}-{match["end"]}'
        default_total = match['total'] if match['total'] != 'TOTAL' else ''
        try:
            print(f'核对实际导出的起止区间 [{default_range}]；Enter 接受，q 停止。', file=self.out, flush=True)
            exported_range = self.input().strip()
            if exported_range.casefold() in STOP_WORDS:
                return None
            print(f'输入该查询实际结果总数 [{default_total}]；q 停止。', file=self.out, flush=True)
            total = self.input().strip()
            if total.casefold() in STOP_WORDS:
                return None
        except EOFError:
            return None
        self._require_clean_page()
        name = _batch_filename(shard, exported_range or default_range, total or default_total,
                               download.suggested_filename)
        output = self.output_dir / name
        with tempfile.TemporaryDirectory(dir=self.output_dir) as folder:
            staging = Path(folder) / name
            download.save_as(str(staging))
            self._require_clean_page()
            os.link(staging, output)
        self.downloads.clear()
        self.waiting_for_export = False
        return name


def _live(args, shards):
    from playwright.sync_api import Error, sync_playwright

    args.output_dir.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(args.cdp_url, timeout=5000)
            pages = [page for context in browser.contexts for page in context.pages if _is_cnki(page.url)]
            if len(pages) != 1:
                raise ValueError('请只保留一个已登录的知网 Chrome 标签页，并打开专业检索。')
            page = ChromePage(pages[0], args.output_dir)
            for shard in shards:
                result = step_shard(shard, page, min_delay=args.min_delay, max_delay=args.max_delay,
                                    sleep_fn=page.polite_sleep)
                print(json.dumps(result, ensure_ascii=False), flush=True)
                if result['status'] == 'aborted':
                    return 1
    except Error as error:
        raise RuntimeError(f'Chrome 连接或页面操作失败：{error}') from error
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shards-file', required=True, type=Path)
    parser.add_argument('--cdp-url', default='http://127.0.0.1:9222')
    parser.add_argument('--allow-remote-cdp', action='store_true')
    parser.add_argument('--output-dir', type=Path, default=Path('cnki-exports'))
    parser.add_argument('--min-delay', type=float, default=MIN_JITTER_SECONDS)
    parser.add_argument('--max-delay', type=float, default=MAX_JITTER_SECONDS)
    parser.add_argument('--max-shards', type=int)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    try:
        _validate_delays(args.min_delay, args.max_delay)
        _validate_cdp(args.cdp_url, args.allow_remote_cdp)
        if args.max_shards is not None and args.max_shards < 1:
            raise ValueError('--max-shards 必须为正整数。')
        shards = [item for item in load_shards(args.shards_file)
                  if item.get('status') not in ('complete', 'empty_confirmed', 'source_no_data')]
        shards = shards[:args.max_shards]
        for shard in shards:
            if not all(isinstance(shard.get(key), str) and shard[key] for key in
                       ('shard_id', 'kns_query_hint', 'db_filter_hint', 'suggested_filename_prefix')):
                raise ValueError('分片缺少检索式、库提示或标准包名。请使用管理端分片 JSON。')
        if args.dry_run:
            print(json.dumps({'status': 'dry_run', 'items': shards}, ensure_ascii=False))
            return 0
        return _live(args, shards) if shards else 0
    except ImportError:
        parser.exit(1, '实时模式需要本地安装 Playwright Python。\n')
    except (EOFError, KeyboardInterrupt):
        parser.exit(1, '操作已停止。\n')
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    sys.exit(main())

from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import math
import os
import re
import threading
import time

import httpx
from habanero.request_class import Request

from .research_store import now


TOTAL_SECONDS = float(os.environ.get('SITE_EXTERNAL_TOTAL_SECONDS', '10'))
MAX_PAGES = int(os.environ.get('SITE_PUBLICATION_MAX_PAGES', '3'))
MAX_BYTES = int(os.environ.get('SITE_EXTERNAL_MAX_BYTES', str(4 * 1024 * 1024)))
CONCURRENCY = int(os.environ.get('SITE_EXTERNAL_CONCURRENCY', '4'))
if not math.isfinite(TOTAL_SECONDS) or min(TOTAL_SECONDS, MAX_PAGES, MAX_BYTES, CONCURRENCY) <= 0:
    raise ValueError('外查时限、页数、响应大小和并发上限必须大于零。')
SLOTS = threading.BoundedSemaphore(CONCURRENCY)
MAILTO = os.environ.get('SITE_CROSSREF_MAILTO', '').strip()
if MAILTO and (len(MAILTO) > 254 or not re.fullmatch(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', MAILTO)):
    raise ValueError('SITE_CROSSREF_MAILTO 必须为有效联系邮箱。')
USER_AGENT = 'Zhiju/0.6' + (f' (mailto:{MAILTO})' if MAILTO else '')
SNAPSHOT_DIR = os.environ.get('SITE_CROSSREF_SNAPSHOT_DIR', '').strip()


class LookupFailure(Exception):
    def __init__(self, kind, message, retry_at=None):
        super().__init__(message)
        self.kind, self.message, self.retry_at = kind, message, retry_at

    def record(self):
        return {'kind': self.kind, 'message': self.message, 'retry_at': self.retry_at}


def retry_time(value):
    current = datetime.now(timezone.utc)
    try:
        if value and value.isdigit():
            target = current + timedelta(seconds=int(value))
        else:
            target = parsedate_to_datetime(value)
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
        return max(current, target).isoformat()
    except (TypeError, ValueError, OverflowError):
        return (current + timedelta(seconds=60)).isoformat()


def snapshot_file(doi):
    if not SNAPSHOT_DIR:
        return None
    slug = re.sub(r'[^A-Za-z0-9._-]+', '_', doi or '').strip('._-')
    return os.path.join(SNAPSHOT_DIR, slug + '.json') if slug else None


def replay_snapshot(doi):
    """Return a captured public response for this DOI, or None when unavailable.

    The bundle only carries the public bibliographic payload that was read from
    the provider; it is a stand-in for a live call and is always reported as
    such, never as an online success.
    """
    path = snapshot_file(doi)
    if not path or not os.path.isfile(path):
        return None
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, 'r', encoding='utf-8') as handle:
            bundle = json.load(handle)
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(bundle, dict) or bundle.get('doi') != doi:
        return None
    body = bundle.get('response')
    message = body.get('message') if isinstance(body, dict) else None
    if not isinstance(message, dict) or not isinstance(message.get('items'), list):
        return None
    if not all(isinstance(item, dict) for item in message['items']):
        return None
    total = message.get('total-results')
    if type(total) is not int or total < 0:
        return None
    captured_at = bundle.get('captured_at')
    if not isinstance(captured_at, str) or not captured_at:
        captured_at = None
    return {'items': message['items'], 'total': total, 'complete': True,
            'queried_at': captured_at, 'error': None, 'source': 'snapshot',
            'snapshot': {'provider': bundle.get('provider') or 'Crossref',
                         'doi': doi, 'captured_at': captured_at,
                         'request': bundle.get('request') if isinstance(bundle.get('request'), dict) else {},
                         'file': os.path.basename(path)}}


async def fetch_page(client, params, budget):
    for attempt in range(2):
        try:
            async with client.stream('GET', 'https://api.crossref.org/works', params=params) as response:
                if response.status_code == 429:
                    raise LookupFailure('rate_limited', '出版题录接口限流，请等待允许的重试时间。', retry_time(response.headers.get('Retry-After')))
                if response.status_code >= 500:
                    if response.headers.get('Retry-After'):
                        raise LookupFailure('unavailable', '出版题录接口暂不可用。', retry_time(response.headers['Retry-After']))
                    if attempt == 0:
                        await asyncio.sleep(0.25)
                        continue
                    raise LookupFailure('unavailable', '出版题录接口暂不可用，已有记录未删除。')
                if response.status_code != 200:
                    raise LookupFailure('unavailable', '出版题录接口未返回可用结果，已有记录未删除。')
                # Identity encoding makes the wire and decoded limits identical.
                if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                    raise LookupFailure('invalid_response', '接口返回了未约定的压缩格式，本次未解析。')
                chunks = []
                async for chunk in response.aiter_bytes(chunk_size=16384):
                    budget[0] += len(chunk)
                    if budget[0] > MAX_BYTES:
                        raise LookupFailure('response_too_large', '外部响应超过大小上限，本次结果不完整。')
                    chunks.append(chunk)
                try:
                    data = json.loads(b''.join(chunks))
                except (ValueError, UnicodeError) as exc:
                    raise LookupFailure('invalid_response', '出版题录接口返回的 JSON 无法解析。') from exc
                message = data.get('message') if isinstance(data, dict) else None
                if (not isinstance(message, dict) or not isinstance(message.get('items'), list)
                        or len(message['items']) > 50 or not all(isinstance(item, dict) for item in message['items'])
                        or type(message.get('total-results')) is not int or message['total-results'] < 0):
                    raise LookupFailure('invalid_response', '出版题录接口返回的分页结构无效。')
                return data
        except httpx.TimeoutException as exc:
            if attempt:
                raise LookupFailure('timeout', '出版题录查询超时，已有记录未删除。') from exc
        except httpx.HTTPError as exc:
            raise LookupFailure('unavailable', '无法连接出版题录接口，已有记录未删除。') from exc
        await asyncio.sleep(0.25)


class BoundedCrossrefRequest(Request):
    def __init__(self, doi, offset, loop, client, budget, deadline):
        super().__init__(mailto=MAILTO or None, ua_string=USER_AGENT, timeout=3,
                         url='https://api.crossref.org', path='/works',
                         filter={'updates': doi}, limit=50, offset=offset, cursor_max=0)
        self.loop, self.client, self.budget, self.deadline = loop, client, budget, deadline
        self.future = None
        self.task = None
        self.cancelled = threading.Event()

    def cancel(self):
        self.cancelled.set()
        if self.future is not None:
            self.future.cancel()

    async def fetch(self, payload):
        self.task = asyncio.current_task()
        return await fetch_page(self.client, payload, self.budget)

    async def close(self):
        self.cancel()
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def _req(self, payload, should_warn):
        if self.cancelled.is_set():
            raise LookupFailure('timeout', '出版题录查询已超过总时长。')
        self.future = asyncio.run_coroutine_threadsafe(self.fetch(payload), self.loop)
        if self.cancelled.is_set():
            self.future.cancel()
            raise LookupFailure('timeout', '出版题录查询已超过总时长。')
        try:
            return self.future.result(timeout=max(0, self.deadline - time.monotonic()))
        except FutureTimeout as exc:
            self.future.cancel()
            raise LookupFailure('timeout', '出版题录查询已超过总时长。') from exc


async def query_crossref_updates(doi):
    if not SLOTS.acquire(blocking=False):
        raise LookupFailure('busy', '外部查询正在处理其他请求，请稍后显式重试。')
    items, total, budget = [], 0, [0]
    active = None
    loop = asyncio.get_running_loop()
    deadline = time.monotonic() + TOTAL_SECONDS
    try:
        async with asyncio.timeout(TOTAL_SECONDS):
            async with httpx.AsyncClient(timeout=3, follow_redirects=False, trust_env=False,
                                         headers={'Accept': 'application/json', 'Accept-Encoding': 'identity', 'User-Agent': USER_AGENT}) as client:
                for page in range(MAX_PAGES):
                    active = BoundedCrossrefRequest(doi, page * 50, loop, client, budget, deadline)
                    data = await asyncio.to_thread(active.do_request)
                    message = data['message']
                    total = message['total-results']
                    items.extend(message['items'])
                    if len(items) >= total:
                        return {'items': items, 'total': total, 'complete': True, 'queried_at': now(), 'error': None, 'source': 'live'}
                    if not message['items']:
                        raise LookupFailure('invalid_response', '接口分页提前结束，查询结果不完整。')
                raise LookupFailure('result_limit', '查询达到分页上限，已有公告已保留，不能据此断言无其他公告。')
    except (TimeoutError, LookupFailure) as exc:
        error = exc if isinstance(exc, LookupFailure) else LookupFailure('timeout', '出版题录查询已超过总时长。')
        if items:
            return {'items': items, 'total': total, 'complete': False, 'queried_at': now(), 'error': error.record(), 'source': 'live'}
        replay = replay_snapshot(doi)
        if replay is not None:
            replay['live_error'] = error.record()
            return replay
        raise error from exc
    finally:
        if active:
            await active.close()
        SLOTS.release()

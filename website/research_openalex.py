"""Bounded, read-only OpenAlex search through the installed PyAlex SDK."""
from __future__ import annotations

import asyncio
from concurrent.futures import CancelledError as FutureCancelled, TimeoutError as FutureTimeout
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import os
import threading
import time
from types import MethodType
from urllib.parse import urlsplit

import httpx
from pyalex import Works

from . import research_external as external


SELECT = ('id', 'doi', 'title', 'display_name', 'publication_year', 'authorships',
          'open_access', 'primary_location', 'best_oa_location')
_PRIVATE_CALL = ContextVar('openalex_private_call', default=False)


class _PrivateCallFilter(logging.Filter):
    def filter(self, record):
        # PyAlex logs query parameters at DEBUG; httpx logs URLs at INFO.
        # Suppress only this adapter's context, without changing SDK globals,
        # logger levels, or logging from unrelated concurrent callers.
        return not _PRIVATE_CALL.get()


for _logger_name in ('pyalex', 'httpx'):
    logging.getLogger(_logger_name).addFilter(_PrivateCallFilter())


def _failure(kind):
    messages = {
        'invalid_query': '检索条件无效或超出允许的分页范围。',
        'configuration': 'OpenAlex 检索配置或访问凭据无效，请联系管理员。',
        'quota_exceeded': 'OpenAlex 查询额度不足，请联系管理员。',
        'invalid_response': 'OpenAlex 返回的数据格式无效，本次未采用。',
        'response_too_large': 'OpenAlex 响应超过大小上限，本次未采用。',
        'timeout': 'OpenAlex 检索已超过允许时长，请稍后显式重试。',
        'unavailable': 'OpenAlex 检索暂不可用，请稍后显式重试。',
    }
    return external.LookupFailure(kind, messages[kind])


def _settings(query, year, open_access, page):
    if (not isinstance(query, str) or not query.strip() or len(query) > 300
            or any(0xD800 <= ord(char) <= 0xDFFF for char in query)
            or type(open_access) is not bool or type(page) is not int or page < 1
            or (year is not None and (type(year) is not int
                or not 1000 <= year <= datetime.now(timezone.utc).year + 1))):
        raise _failure('invalid_query')
    try:
        per_page = int(os.environ.get('SITE_SEARCH_PAGE_SIZE', '20'))
        max_pages = int(os.environ.get('SITE_SEARCH_MAX_PAGES', '10'))
    except ValueError:
        raise _failure('configuration') from None
    if not 1 <= per_page <= 100 or max_pages < 1:
        raise _failure('configuration')
    key = os.environ.get('SITE_OPENALEX_API_KEY', '')
    # HTTP bearer credentials must be printable ASCII, with no header controls.
    if len(key) > 4096 or any(not 33 <= ord(char) <= 126 for char in key):
        raise _failure('configuration')
    if page > max_pages or page * per_page > 10000:
        raise _failure('invalid_query')
    return query.strip(), per_page, max_pages, key


def _reject_constant(value):
    raise ValueError('Non-JSON numeric constant')


class _SDKResponse:
    """Response protocol used by PyAlex, retaining the actual HTTP status/body.

    Validation precedes SDK Work(dict) coercion, but PyAlex itself still performs
    the request construction, status check, and OpenAlexResponseList unwrapping.
    JSON parsing happens in the SDK worker, not on the event loop.
    """

    def __init__(self, response, body, page, per_page):
        self.response, self.body = response, body
        self.status_code = response.status_code
        self.page, self.per_page = page, per_page

    def raise_for_status(self):
        self.response.raise_for_status()

    def json(self):
        try:
            data = json.loads(self.body, parse_constant=_reject_constant)
        except (ValueError, UnicodeError, RecursionError):
            raise _failure('invalid_response') from None
        meta = data.get('meta') if isinstance(data, dict) else None
        items = data.get('results') if isinstance(data, dict) else None
        if (not isinstance(meta, dict) or type(meta.get('count')) is not int or meta['count'] < 0
                or type(meta.get('page')) is not int or meta['page'] != self.page
                or type(meta.get('per_page')) is not int or meta['per_page'] != self.per_page
                or not isinstance(items, list) or len(items) > self.per_page
                or len(items) > meta['count']
                or not all(isinstance(item, dict) and item.keys() <= set(SELECT) for item in items)):
            raise _failure('invalid_response')
        return data


class _Retryable(Exception):
    pass


class _Session:
    """Synchronous SDK session facade; all actual I/O stays on the async loop."""

    def __init__(self, loop, client, deadline, page, per_page):
        self.loop, self.client, self.deadline = loop, client, deadline
        self.page, self.per_page = page, per_page
        self.used_bytes = 0
        self.cancelled = threading.Event()
        self.future = None
        self.task = None

    async def fetch(self, url):
        self.task = asyncio.current_task()
        if self.cancelled.is_set():
            raise asyncio.CancelledError
        target = urlsplit(url)
        if (target.scheme != 'https' or target.netloc != 'api.openalex.org'
                or target.path != '/works' or target.fragment):
            raise _failure('configuration')
        for attempt in range(2):
            try:
                async with self.client.stream('GET', url) as response:
                    status = response.status_code
                    if status == 429:
                        raise external.LookupFailure('rate_limited', 'OpenAlex 检索限流，请等待允许的重试时间。',
                                                     external.retry_time(response.headers.get('Retry-After')))
                    if status in (401, 403):
                        raise _failure('configuration')
                    if status == 402:
                        raise _failure('quota_exceeded')
                    if status >= 500:
                        if response.headers.get('Retry-After'):
                            error = _failure('unavailable')
                            error.retry_at = external.retry_time(response.headers['Retry-After'])
                            raise error
                        raise _Retryable
                    if status != 200:
                        raise _failure('unavailable')
                    # Never decode unbounded compressed data, even if the server
                    # ignores Accept-Encoding. Read chunks without rebuffering so
                    # bytes consumed before a read timeout count against retries.
                    if response.headers.get('Content-Encoding', 'identity').strip().lower() != 'identity':
                        raise _failure('invalid_response')
                    length = response.headers.get('Content-Length')
                    if length is not None:
                        try:
                            declared = int(length)
                        except ValueError:
                            raise _failure('invalid_response') from None
                        if declared < 0:
                            raise _failure('invalid_response')
                        if declared + self.used_bytes > external.MAX_BYTES:
                            raise _failure('response_too_large')
                    chunks = []
                    async for chunk in response.aiter_bytes():
                        self.used_bytes += len(chunk)
                        if self.used_bytes > external.MAX_BYTES:
                            raise _failure('response_too_large')
                        chunks.append(chunk)
                    return _SDKResponse(response, b''.join(chunks), self.page, self.per_page)
            except httpx.TimeoutException:
                kind = 'timeout'
            except (httpx.TransportError, _Retryable):
                kind = 'unavailable'
            except httpx.HTTPError:
                raise _failure('unavailable') from None
            if attempt:
                raise _failure(kind) from None
            # Only one extra read attempt, inside the original total deadline.
            await asyncio.sleep(0.25)

    def get(self, url, *, auth=None):
        # Intentionally do not apply SDK OpenAlexAuth(config): credentials come
        # solely from this call's server-side environment and client headers.
        if self.cancelled.is_set() or time.monotonic() >= self.deadline:
            raise _failure('timeout')
        self.future = asyncio.run_coroutine_threadsafe(self.fetch(url), self.loop)
        if self.cancelled.is_set():
            self.future.cancel()
            raise _failure('timeout')
        try:
            return self.future.result(timeout=max(0, self.deadline - time.monotonic()))
        except (FutureTimeout, FutureCancelled):
            self.future.cancel()
            raise _failure('timeout') from None

    async def close(self):
        # The total deadline or a disconnected caller can cancel us again while
        # aclose is running. Shield that cleanup and propagate cancellation only
        # after the stream is closed, never releasing a live request's slot.
        cleanup = asyncio.create_task(self._close())
        interrupted = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                interrupted = True
        cleanup.result()
        if interrupted:
            raise asyncio.CancelledError

    async def _close(self):
        self.cancelled.set()
        if self.future is not None:
            self.future.cancel()
        # Let an already scheduled fetch register its task. A late worker also
        # checks cancelled before scheduling and the coroutine checks it on entry.
        await asyncio.sleep(0)
        if self.task is not None and not self.task.done() and not self.task.cancelling():
            # A second cancel can interrupt the first cancellation's aclose().
            self.task.cancel()
        if self.task is not None:
            await asyncio.gather(self.task, return_exceptions=True)


def _sdk_query(query, year, open_access, page, per_page, bridge):
    token = _PRIVATE_CALL.set(True)
    try:
        works = Works().search(query).select(list(SELECT))
        if year is not None:
            works.filter(publication_year=year)
        if open_access:
            works.filter(open_access={'is_oa': True})
        original_get = works._get_from_url

        def controlled_get(instance, url, session=None):
            return original_get(url, session=bridge)

        # Works.url derives its endpoint from the class name: do not subclass
        # Works or patch SDK globals. Bind only this instance's transport hook.
        works._get_from_url = MethodType(controlled_get, works)
        results = works.get(page=page, per_page=per_page)
        return [dict(item) for item in results], results.meta['count']
    except external.LookupFailure:
        raise
    except Exception:
        # Never expose a SDK/HTTP exception containing queries or upstream text.
        raise _failure('invalid_response') from None
    finally:
        _PRIVATE_CALL.reset(token)


async def query_openalex(query, *, year=None, open_access=False, page=1):
    """Return one basic page of public records; no cache, store, or workbench lock.

    has_more means another page is available *within* configured/basic-page caps.
    Invalid input/configuration and all external failures raise LookupFailure.
    """
    started = time.monotonic()
    query, per_page, max_pages, key = _settings(query, year, open_access, page)
    if not external.SLOTS.acquire(blocking=False):
        raise external.LookupFailure('busy', '外部查询正在处理其他请求，请稍后显式重试。')
    deadline = started + min(10.0, external.TOTAL_SECONDS)
    bridge = None
    try:
        async with asyncio.timeout(max(0, deadline - time.monotonic())):
            headers = {'Accept': 'application/json', 'Accept-Encoding': 'identity', 'User-Agent': 'Zhiju/0.6'}
            if key:
                headers['Authorization'] = f'Bearer {key}'
            async with httpx.AsyncClient(timeout=3, follow_redirects=False, trust_env=False, headers=headers) as client:
                bridge = _Session(asyncio.get_running_loop(), client, deadline, page, per_page)
                try:
                    items, total = await asyncio.to_thread(_sdk_query, query, year, open_access, page, per_page, bridge)
                finally:
                    # Await response-stream cancellation BEFORE closing the client
                    # or releasing the shared slot, including caller cancellation.
                    await bridge.close()
            return {'items': items, 'total': total, 'page': page, 'per_page': per_page,
                    'has_more': bool(items) and page * per_page < total and page < max_pages
                                and (page + 1) * per_page <= 10000,
                    'queried_at': datetime.now(timezone.utc).isoformat(), 'error': None}
    except TimeoutError:
        raise _failure('timeout') from None
    finally:
        external.SLOTS.release()

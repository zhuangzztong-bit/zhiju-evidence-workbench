import asyncio
from datetime import datetime, timezone
import io
import json
import logging
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
import pyalex
from pyalex import api
from website import research_external as external
from website import research_openalex as openalex


FIELDS = {'id', 'doi', 'title', 'display_name', 'publication_year', 'authorships',
          'open_access', 'primary_location', 'best_oa_location'}
WORK = {'id': 'https://openalex.org/W123', 'doi': 'https://doi.org/10.1234/test',
        'title': 'Synthetic public record', 'display_name': 'Synthetic public record',
        'publication_year': 2024, 'authorships': [{'author': {'display_name': 'A. Author'}}],
        'open_access': {'is_oa': True}, 'primary_location': None, 'best_oa_location': None}


class Body(httpx.AsyncByteStream):
    def __init__(self, data, *, wait=None, fail=False):
        self.data, self.wait, self.fail = data, wait, fail
        self.started = asyncio.Event()
        self.closed = False

    async def __aiter__(self):
        self.started.set()
        yield self.data
        if self.wait is not None:
            await self.wait.wait()
        if self.fail:
            raise httpx.ReadTimeout('private upstream text')

    async def aclose(self):
        # Cleanup is asynchronous too: callers must await it, not just cancel a thread.
        await asyncio.sleep(0)
        self.closed = True


def response(items=None, total=None, page=1, per_page=20, **kwargs):
    items = [dict(WORK)] if items is None else items
    data = {'results': items, 'meta': {'count': len(items) if total is None else total,
                                     'page': page, 'per_page': per_page}}
    return httpx.Response(200, stream=Body(json.dumps(data).encode()), **kwargs)


class OpenAlexTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'SITE_OPENALEX_API_KEY': '',
                                          'SITE_SEARCH_PAGE_SIZE': '20',
                                          'SITE_SEARCH_MAX_PAGES': '10'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.requests = []
        self.clients = []
        self.client_options = []

    async def query(self, handler, query='synthetic query', **kwargs):
        original_client = httpx.AsyncClient

        def handle(request):
            self.requests.append(request)
            return handler(request)

        def client_factory(**options):
            self.client_options.append(options)
            client = original_client(transport=httpx.MockTransport(handle), **options)
            self.clients.append(client)
            return client

        with patch.object(openalex.httpx, 'AsyncClient', side_effect=client_factory), \
                patch.object(api, '_get_requests_session', side_effect=AssertionError('uncontrolled SDK session')):
            return await openalex.query_openalex(query, **kwargs)

    async def test_real_sdk_builds_filters_page_two_and_unwraps_records(self):
        original_get = api.BaseOpenAlex.get
        sdk_results = []
        main_thread = threading.get_ident()

        def sdk_get(instance, *args, **kwargs):
            self.assertIs(type(instance), pyalex.Works)
            self.assertNotEqual(threading.get_ident(), main_thread)
            result = original_get(instance, *args, **kwargs)
            sdk_results.append(result)
            return result

        with patch.object(api.BaseOpenAlex, 'get', sdk_get):
            result = await self.query(lambda request: response(total=50, page=2),
                                      query='  中文 A&B / test  ', year=2024, open_access=True, page=2)
        params = self.requests[0].url.params
        self.assertEqual(str(self.requests[0].url.copy_with(query=None)), 'https://api.openalex.org/works')
        self.assertEqual(params['search'], '中文 A&B / test')
        self.assertEqual(set(params['filter'].split(',')), {'publication_year:2024', 'open_access.is_oa:true'})
        self.assertEqual(params['page'], '2')
        self.assertEqual(params['per-page'], '20')
        self.assertEqual(set(params['select'].split(',')), FIELDS)
        self.assertNotIn('cursor', params)
        self.assertNotIn('Authorization', self.requests[0].headers)
        self.assertIsInstance(sdk_results[0], api.OpenAlexResponseList)
        self.assertIsInstance(sdk_results[0][0], api.Work)
        self.assertEqual(result['items'], [WORK])
        self.assertIs(type(result['items'][0]), dict)
        self.assertEqual({k: result[k] for k in ('total', 'page', 'per_page', 'has_more', 'error')},
                         {'total': 50, 'page': 2, 'per_page': 20, 'has_more': True, 'error': None})
        self.assertEqual(datetime.fromisoformat(result['queried_at']).utcoffset().total_seconds(), 0)
        self.assertFalse(self.client_options[0]['follow_redirects'])
        self.assertFalse(self.client_options[0]['trust_env'])
        self.assertEqual(self.requests[0].headers['Accept-Encoding'], 'identity')
        self.assertTrue(self.clients[0].is_closed)

    async def test_key_is_header_only_and_global_config_is_ignored_and_unchanged(self):
        with patch.dict(api.config, {'api_key': 'unrelated-global-secret', 'email': 'private@example.org'}):
            before = dict(api.config)
            with patch.dict(os.environ, {'SITE_OPENALEX_API_KEY': 'test-only-secret'}):
                result = await self.query(lambda request: response())
            self.assertEqual(api.config, before)
            await self.query(lambda request: response())
        self.assertEqual(self.requests[0].headers['Authorization'], 'Bearer test-only-secret')
        self.assertNotIn('test-only-secret', str(self.requests[0].url))
        self.assertNotIn('test-only-secret', json.dumps(result))
        self.assertNotIn('Authorization', self.requests[1].headers)
        self.assertNotIn('From', self.requests[1].headers)
        self.assertNotIn('filter', self.requests[1].url.params)

    async def test_sdk_and_http_debug_logs_do_not_expose_query_or_key(self):
        output = io.StringIO()
        handler = logging.StreamHandler(output)
        loggers = [logging.getLogger(name) for name in ('pyalex', 'httpx')]
        levels = [logger.level for logger in loggers]
        for logger in loggers:
            logger.addHandler(handler)
            logger.setLevel(logging.DEBUG)
        try:
            with patch.dict(os.environ, {'SITE_OPENALEX_API_KEY': 'private-key-marker'}):
                await self.query(lambda request: response(), query='private-query-marker')
            logging.getLogger('pyalex').debug('unrelated-sdk-message')
        finally:
            for logger, level in zip(loggers, levels):
                logger.removeHandler(handler)
                logger.setLevel(level)
        self.assertNotIn('private-query-marker', output.getvalue())
        self.assertNotIn('private-key-marker', output.getvalue())
        self.assertIn('unrelated-sdk-message', output.getvalue())

    async def test_input_validation_precedes_network(self):
        cases = [({'query': value}) for value in ('', '   ', 'x' * 301, None, 2)]
        cases += [{'year': value} for value in (True, '2024', 2024.0, 999, datetime.now(timezone.utc).year + 2)]
        cases += [{'open_access': value} for value in (None, 0, 1, 'true')]
        cases += [{'page': value} for value in (True, '2', 2.0, 0, -1, 11)]
        for values in cases:
            with self.subTest(values=values), self.assertRaises(external.LookupFailure) as caught:
                await self.query(lambda request: response(), **values)
            self.assertEqual(caught.exception.kind, 'invalid_query')
        self.assertEqual(self.requests, [])

    async def test_config_is_bounded_and_key_controls_rejected(self):
        cases = [('SITE_SEARCH_PAGE_SIZE', value) for value in ('0', '101', '200', 'x', '1.5')]
        cases += [('SITE_SEARCH_MAX_PAGES', value) for value in ('0', '-1', 'x')]
        cases += [('SITE_OPENALEX_API_KEY', value) for value in ('bad\nkey', 'bad\rkey', 'bad\tkey',
                                                               'bad\x00key', 'bad\x7fkey', 'bad\x85key')]
        messages = set()
        for key, value in cases:
            # A fake environment also exercises NUL, which Windows refuses to
            # place in the process environment in the first place.
            environment = {**os.environ, key: value}
            with self.subTest(key=key, value=value), patch.object(openalex.os, 'environ', environment), \
                    self.assertRaises(external.LookupFailure) as caught:
                await self.query(lambda request: response())
            self.assertEqual(caught.exception.kind, 'configuration')
            messages.add(caught.exception.message)
            if key == 'SITE_OPENALEX_API_KEY':
                self.assertNotIn(value, caught.exception.message)
        self.assertEqual(len(messages), 1)
        self.assertEqual(self.requests, [])

    async def test_pagination_caps_and_has_more(self):
        with patch.dict(os.environ, {'SITE_SEARCH_PAGE_SIZE': '100', 'SITE_SEARCH_MAX_PAGES': '200'}):
            result = await self.query(lambda request: response(total=20000, page=100, per_page=100), page=100)
            self.assertFalse(result['has_more'])
            with self.assertRaises(external.LookupFailure):
                await self.query(lambda request: response(), page=101)
        with patch.dict(os.environ, {'SITE_SEARCH_MAX_PAGES': '2'}):
            result = await self.query(lambda request: response(total=1000, page=2), page=2)
            self.assertFalse(result['has_more'])
        result = await self.query(lambda request: response([]))
        self.assertEqual(result['total'], 0)
        self.assertFalse(result['has_more'])

    async def test_auth_and_quota_failures_are_fixed_and_not_retried(self):
        for status, kind in ((401, 'configuration'), (403, 'configuration'), (402, 'quota_exceeded')):
            stream = Body(b'private-query-marker private-key-marker')
            before = len(self.requests)
            with self.subTest(status=status), self.assertRaises(external.LookupFailure) as caught:
                await self.query(lambda request: httpx.Response(status, stream=stream))
            self.assertEqual(caught.exception.kind, kind)
            self.assertNotIn('private-', str(caught.exception))
            self.assertEqual(len(self.requests) - before, 1)
            self.assertTrue(stream.closed)

    async def test_429_respects_seconds_and_http_date_without_retry(self):
        for value in ('120', 'Fri, 20 Nov 2037 10:00:00 GMT', 'broken'):
            stream = Body(b'private')
            before = len(self.requests)
            with self.subTest(value=value), self.assertRaises(external.LookupFailure) as caught:
                await self.query(lambda request: httpx.Response(429, stream=stream, headers={'Retry-After': value}))
            self.assertEqual(caught.exception.kind, 'rate_limited')
            retry = datetime.fromisoformat(caught.exception.retry_at)
            self.assertGreater((retry - datetime.now(timezone.utc)).total_seconds(), 55)
            if value.startswith('Fri'):
                self.assertEqual(retry.year, 2037)
            self.assertEqual(len(self.requests) - before, 1)
            self.assertTrue(stream.closed)

    async def test_503_retry_after_is_not_automatically_retried(self):
        with self.assertRaises(external.LookupFailure) as caught:
            await self.query(lambda request: httpx.Response(503, headers={'Retry-After': '120'}))
        self.assertEqual(caught.exception.kind, 'unavailable')
        self.assertIsNotNone(caught.exception.retry_at)
        self.assertEqual(len(self.requests), 1)

    async def test_transient_read_or_server_failure_has_only_one_extra_attempt(self):
        for mode in ('server', 'read', 'connect'):
            attempts = []

            def handler(request):
                attempts.append(request)
                if len(attempts) == 1:
                    if mode == 'read':
                        raise httpx.ReadTimeout('private')
                    if mode == 'connect':
                        raise httpx.ConnectError('private')
                    return httpx.Response(503)
                return response()

            with self.subTest(mode=mode):
                self.assertEqual((await self.query(handler))['items'], [WORK])
                self.assertEqual(len(attempts), 2)
        before = len(self.requests)
        with self.assertRaises(external.LookupFailure):
            await self.query(lambda request: httpx.Response(500))
        self.assertEqual(len(self.requests) - before, 2)

    async def test_timeout_closes_stream_client_and_releases_shared_slot(self):
        stream = Body(b'{', wait=asyncio.Event())
        slots = threading.BoundedSemaphore(1)
        with patch.object(external, 'SLOTS', slots), patch.object(external, 'TOTAL_SECONDS', 0.2):
            started = time.monotonic()
            with self.assertRaises(external.LookupFailure) as caught:
                await self.query(lambda request: httpx.Response(200, stream=stream))
            self.assertEqual(caught.exception.kind, 'timeout')
            self.assertLess(time.monotonic() - started, 1)
            self.assertTrue(stream.closed)
            self.assertTrue(self.clients[0].is_closed)
            self.assertTrue(slots.acquire(blocking=False))
            slots.release()
        result = await self.query(lambda request: response())
        self.assertIsNone(result['error'])

    async def test_caller_cancellation_cleans_up_without_blocking_event_loop(self):
        stream = Body(b'{', wait=asyncio.Event())
        task = asyncio.create_task(self.query(lambda request: httpx.Response(200, stream=stream)))
        await asyncio.wait_for(stream.started.wait(), timeout=1)
        # This coroutine is running while the SDK thread waits for asynchronous I/O.
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stream.closed)
        self.assertTrue(self.clients[0].is_closed)

    async def test_second_cancellation_cannot_interrupt_response_close(self):
        closing, allow_close = asyncio.Event(), asyncio.Event()

        class SlowCloseBody(Body):
            async def aclose(self):
                closing.set()
                await allow_close.wait()
                self.closed = True

        stream = SlowCloseBody(b'{', wait=asyncio.Event())
        slots = threading.BoundedSemaphore(1)
        with patch.object(external, 'SLOTS', slots):
            task = asyncio.create_task(self.query(lambda request: httpx.Response(200, stream=stream)))
            await asyncio.wait_for(stream.started.wait(), 1)
            task.cancel()
            await asyncio.wait_for(closing.wait(), 1)
            task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(slots.acquire(blocking=False), 'slot must remain held through stream cleanup')
            allow_close.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(stream.closed)
            self.assertTrue(self.clients[0].is_closed)
            self.assertTrue(slots.acquire(blocking=False))
            slots.release()

    async def test_timeout_in_headers_and_retry_wait_share_total_budget(self):
        async def never_headers(request):
            await asyncio.Event().wait()

        with patch.object(external, 'TOTAL_SECONDS', 0.1):
            for handler in (never_headers, lambda request: httpx.Response(503)):
                before = len(self.requests)
                with self.subTest(handler=handler), self.assertRaises(external.LookupFailure) as caught:
                    await self.query(handler)
                self.assertEqual(caught.exception.kind, 'timeout')
                self.assertEqual(len(self.requests) - before, 1)
                self.assertTrue(self.clients[-1].is_closed)

    async def test_busy_uses_existing_shared_slots_without_starting_client(self):
        acquired = []
        while external.SLOTS.acquire(blocking=False):
            acquired.append(True)
        try:
            with self.assertRaises(external.LookupFailure) as caught:
                await self.query(lambda request: response())
            self.assertEqual(caught.exception.kind, 'busy')
            self.assertEqual(self.clients, [])
        finally:
            for _ in acquired:
                external.SLOTS.release()

    async def test_large_response_and_declared_size_are_rejected_and_closed(self):
        for headers in ({}, {'Content-Length': '99999'}):
            stream = Body(b' ' * 200)
            with self.subTest(headers=headers), patch.object(external, 'MAX_BYTES', 100), \
                    self.assertRaises(external.LookupFailure) as caught:
                await self.query(lambda request: httpx.Response(200, headers=headers, stream=stream))
            self.assertEqual(caught.exception.kind, 'response_too_large')
            self.assertTrue(stream.closed)

    async def test_response_byte_budget_is_cumulative_across_retry(self):
        first = Body(b' ' * 80, fail=True)
        second = Body(b' ' * 80)
        streams = iter([first, second])
        with patch.object(external, 'MAX_BYTES', 100), self.assertRaises(external.LookupFailure) as caught:
            await self.query(lambda request: httpx.Response(200, stream=next(streams)))
        self.assertEqual(caught.exception.kind, 'response_too_large')
        self.assertEqual(len(self.requests), 2)
        self.assertTrue(first.closed and second.closed)

    async def test_redirect_compression_and_bad_json_are_not_retried(self):
        cases = [(302, {'Location': 'http://127.0.0.1/private'}, b'{}', 'unavailable'),
                 (200, {'Content-Encoding': 'gzip'}, b'not a gzip stream', 'invalid_response'),
                 (200, {'Content-Encoding': 'br'}, b'private', 'invalid_response'),
                 (200, {}, b'not json private', 'invalid_response')]
        for status, headers, body, kind in cases:
            stream = Body(body)
            before = len(self.requests)
            with self.subTest(status=status, headers=headers), self.assertRaises(external.LookupFailure) as caught:
                await self.query(lambda request: httpx.Response(status, headers=headers, stream=stream))
            self.assertEqual(caught.exception.kind, kind)
            self.assertTrue(stream.closed)
            self.assertEqual(len(self.requests) - before, 1)

    async def test_invalid_items_and_meta_cannot_be_coerced_into_sdk_success(self):
        valid = {'results': [WORK], 'meta': {'count': 1, 'page': 1, 'per_page': 20}}
        cases = [[], {}, {'results': {}, 'meta': valid['meta']},
                 {'results': [list(WORK.items())], 'meta': valid['meta']},
                 {'results': [WORK] * 21, 'meta': {'count': 21, 'page': 1, 'per_page': 20}},
                 {'results': [{**WORK, 'abstract_inverted_index': {'secret': [0]}}], 'meta': valid['meta']}]
        for key, value in (('count', -1), ('count', True), ('count', '1'), ('page', 2),
                           ('page', True), ('per_page', 100), ('per_page', True)):
            cases.append({**valid, 'meta': {**valid['meta'], key: value}})
        for data in cases:
            with self.subTest(data=data), self.assertRaises(external.LookupFailure) as caught:
                await self.query(lambda request: httpx.Response(200, stream=Body(json.dumps(data).encode())))
            self.assertEqual(caught.exception.kind, 'invalid_response')


if __name__ == '__main__':
    unittest.main(verbosity=2)

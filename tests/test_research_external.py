import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from website import research_external as external


class Body(httpx.AsyncByteStream):
    def __init__(self, data, delay=0):
        self.data, self.delay, self.closed = data, delay, False

    async def __aiter__(self):
        if self.delay:
            await asyncio.sleep(self.delay)
        yield self.data

    async def aclose(self):
        self.closed = True


def response(items, total=None, **kwargs):
    payload = {'message': {'items': items, 'total-results': len(items) if total is None else total}}
    return httpx.Response(200, stream=Body(json.dumps(payload).encode()), **kwargs)


class ExternalTest(unittest.IsolatedAsyncioTestCase):
    async def query(self, handler):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(external.httpx, 'AsyncClient', return_value=client):
            return await external.query_crossref_updates('10.1234/test')

    async def test_habanero_builds_bounded_query(self):
        requests = []
        def handler(request):
            requests.append(request)
            return response([{'DOI': '10.1234/notice'}])
        result = await self.query(handler)
        self.assertTrue(result['complete'])
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['items'][0]['DOI'], '10.1234/notice')
        self.assertEqual(requests[0].url.host, 'api.crossref.org')
        self.assertEqual(requests[0].url.params['filter'], 'updates:10.1234/test')
        self.assertEqual(requests[0].url.params['rows'], '50')
        self.assertEqual(requests[0].url.params['offset'], '0')
        self.assertNotIn('cursor', requests[0].url.params)

    async def test_rate_limit_obeys_retry_after(self):
        with self.assertRaises(external.LookupFailure) as caught:
            await self.query(lambda request: httpx.Response(429, headers={'Retry-After': '120'}))
        self.assertEqual(caught.exception.kind, 'rate_limited')
        retry = datetime.fromisoformat(caught.exception.retry_at)
        self.assertGreater((retry - datetime.now(timezone.utc)).total_seconds(), 115)
        date = 'Fri, 20 Nov 2037 10:00:00 GMT'
        with self.assertRaises(external.LookupFailure) as caught:
            await self.query(lambda request: httpx.Response(429, headers={'Retry-After': date}))
        self.assertEqual(datetime.fromisoformat(caught.exception.retry_at).year, 2037)

    async def test_partial_keeps_first_page(self):
        calls = []
        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                return response([{'DOI': f'10.1234/{i}'} for i in range(50)], total=51)
            return httpx.Response(429, headers={'Retry-After': '60'})
        result = await self.query(handler)
        self.assertFalse(result['complete'])
        self.assertEqual(len(result['items']), 50)
        self.assertEqual(result['error']['kind'], 'rate_limited')
        self.assertEqual(calls[1].url.params['offset'], '50')

    async def test_page_and_byte_limits(self):
        calls = []
        def handler(request):
            calls.append(request)
            return response([{'DOI': f'10.1234/{len(calls)}-{i}'} for i in range(50)], total=1000)
        result = await self.query(handler)
        self.assertEqual(len(calls), external.MAX_PAGES)
        self.assertFalse(result['complete'])
        self.assertEqual(result['error']['kind'], 'result_limit')
        with patch.object(external, 'MAX_BYTES', 16), self.assertRaises(external.LookupFailure) as caught:
            await self.query(lambda request: response([{'DOI': '10.1234/large'}]))
        self.assertEqual(caught.exception.kind, 'response_too_large')

    async def test_timeout_cancels_stream_and_frees_slot(self):
        stream = Body(b'{}', delay=5)
        with patch.object(external, 'TOTAL_SECONDS', 0.15), self.assertRaises(external.LookupFailure) as caught:
            await self.query(lambda request: httpx.Response(200, stream=stream))
        self.assertEqual(caught.exception.kind, 'timeout')
        self.assertTrue(stream.closed)
        result = await self.query(lambda request: response([]))
        self.assertTrue(result['complete'])

    async def test_invalid_response_redirect_and_encoding_are_not_followed(self):
        for build in [lambda: httpx.Response(302, headers={'Location': 'http://127.0.0.1/private'}),
                      lambda: httpx.Response(200, stream=Body(b'not json')),
                      lambda: response([], headers={'Content-Encoding': 'gzip'})]:
            with self.subTest(build=build), self.assertRaises(external.LookupFailure):
                await self.query(lambda request: build())

    async def test_concurrency_rejects_without_queue(self):
        slots = [external.SLOTS.acquire(blocking=False) for _ in range(4)]
        self.assertTrue(all(slots))
        try:
            with self.assertRaises(external.LookupFailure) as caught:
                await self.query(lambda request: response([]))
            self.assertEqual(caught.exception.kind, 'busy')
        finally:
            for acquired in slots:
                if acquired:
                    external.SLOTS.release()


def bundle(doi='10.1234/test'):
    return {'provider': 'Crossref', 'doi': doi, 'captured_at': '2026-11-19T15:56:57+00:00',
            'request': {'url': 'https://api.crossref.org/works', 'params': {'filter': f'updates:{doi}'}},
            'response': {'message': {'total-results': 1, 'items': [{'DOI': '10.1234/notice', 'title': ['撤稿公告'],
                                                                     'update-to': [{'DOI': doi, 'type': 'retraction'}]}]}}}


class SnapshotReplayTest(unittest.IsolatedAsyncioTestCase):
    async def query(self, handler):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(external.httpx, 'AsyncClient', return_value=client):
            return await external.query_crossref_updates('10.1234/test')

    def write(self, folder, payload):
        path = Path(folder) / '10.1234_test.json'
        path.write_text(json.dumps(payload), encoding='utf-8')
        return path

    async def test_snapshot_replays_only_after_a_failed_live_call(self):
        with tempfile.TemporaryDirectory() as folder:
            self.write(folder, bundle())
            with patch.object(external, 'SNAPSHOT_DIR', folder), patch.object(external, 'TOTAL_SECONDS', 0.15):
                result = await self.query(lambda request: httpx.Response(200, stream=Body(b'{}', delay=5)))
            self.assertEqual(result['source'], 'snapshot')
            self.assertEqual(result['live_error']['kind'], 'timeout')
            self.assertEqual(result['items'][0]['DOI'], '10.1234/notice')
            self.assertEqual(result['snapshot']['captured_at'], '2026-11-19T15:56:57+00:00')
            self.assertEqual(result['snapshot']['file'], '10.1234_test.json')

    async def test_snapshot_is_not_used_for_another_doi_or_without_a_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            self.write(folder, bundle('10.1234/other'))
            with patch.object(external, 'SNAPSHOT_DIR', folder):
                with self.assertRaises(external.LookupFailure) as caught:
                    await self.query(lambda request: httpx.Response(503))
                self.assertEqual(caught.exception.kind, 'unavailable')
            with patch.object(external, 'SNAPSHOT_DIR', ''):
                with self.assertRaises(external.LookupFailure):
                    await self.query(lambda request: httpx.Response(503))

    async def test_live_success_is_never_replaced_by_a_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            self.write(folder, bundle())
            with patch.object(external, 'SNAPSHOT_DIR', folder):
                result = await self.query(lambda request: response([{'DOI': '10.1234/live'}]))
            self.assertEqual(result['source'], 'live')
            self.assertNotIn('snapshot', result)
            self.assertEqual(result['items'][0]['DOI'], '10.1234/live')


if __name__ == '__main__':
    unittest.main(verbosity=2)

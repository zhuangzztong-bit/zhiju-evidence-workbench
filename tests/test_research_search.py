import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ['SITE_NOTES_AI_ENABLED'] = 'false'
import httpx
import pymupdf
from website.app import create_app
from website.research_external import LookupFailure


WORK = {'id': 'https://openalex.org/W123', 'title': '公开合成题录', 'doi': 'https://doi.org/10.1234/test',
        'publication_year': 2024, 'authorships': [{'author': {'display_name': '作者甲'}}],
        'primary_location': {'landing_page_url': 'https://example.org/article'}, 'best_oa_location': None,
        'open_access': {'is_oa': False}}
RESULT = {'items': [WORK], 'total': 42, 'page': 1, 'per_page': 20, 'has_more': True,
          'queried_at': '2026-11-20T06:00:00+00:00', 'error': None}


class SearchTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(dir='D:/CodexWork/tmp/zhiju-v06-test')
        self.app = create_app(data_dir=self.temp.name, base_url='http://testserver')
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver', headers={'Origin': 'http://testserver'})
        reg = await self.client.post('/api/auth/register', json={'username': 'search_synthetic', 'password': 'Synthetic-Pass-12345', 'display_name': '合成检索者'})
        self.client.headers['X-CSRF-Token'] = reg.json()['csrf_token']
        self.jid = (await self.client.post('/api/jobs', json={'title': '合成检索测试'})).json()['job']['id']
        self.base = f'/api/jobs/{self.jid}/research'

    async def asyncTearDown(self):
        await self.client.aclose()
        self.app.state.service.notes.close()
        self.temp.cleanup()

    async def search(self, values=None, status=200):
        response = await self.client.post(self.base + '/search', json=values or {'query': 'public synthetic'})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    async def test_search_preview_cache_and_explicit_import(self):
        with patch('website.research_openalex.query_openalex', new_callable=AsyncMock, return_value=RESULT) as remote:
            result = await self.search()
            self.assertEqual(result['search']['status'], 'success')
            self.assertFalse(result['search']['cached'])
            self.assertTrue(result['search']['has_more'])
            row = result['rows'][0]
            self.assertEqual(row['metadata']['authors'], ['作者甲'])
            self.assertEqual(row['metadata']['urls'], ['https://example.org/article', 'https://openalex.org/W123'])
            self.assertEqual(row['provenance']['source_id'], WORK['id'])
            self.assertFalse(list(Path(self.temp.name).rglob('research.sqlite3')))
            cached = await self.search()
            self.assertTrue(cached['search']['cached'])
            self.assertEqual(remote.await_count, 1)
            committed = await self.client.post(self.base + '/imports/commit', json={'preview_id': cached['preview_id'], 'selected': [{'candidate_id': '1', 'decision': 'new'}]})
            self.assertEqual(committed.json()['counts']['added'], 1)
            overview = (await self.client.get(self.base + '/overview')).json()
            self.assertEqual(len(overview['works']), 1)
            self.assertEqual(overview['works'][0]['files'], [])
            self.assertEqual(overview['works'][0]['provenance'][0]['query'], 'public synthetic')

    async def test_pagination_filters_and_only_allowed_inputs_sent(self):
        with patch('website.research_openalex.query_openalex', new_callable=AsyncMock, return_value={**RESULT, 'page': 2}) as remote:
            result = await self.search({'query': 'public', 'year': 2024, 'open_access': True, 'page': 2, 'notes': 'PRIVATE_NOTE', 'manuscript': 'PRIVATE_MANUSCRIPT'})
            remote.assert_awaited_once_with('public', year=2024, open_access=True, page=2)
            self.assertEqual(result['search']['page'], 2)
            self.assertNotIn('PRIVATE_', str(result))

    async def test_failure_preserves_success_and_rate_limit_cannot_be_bypassed(self):
        with patch('website.research_openalex.query_openalex', new_callable=AsyncMock, return_value=RESULT) as remote:
            first = await self.search()
            remote.side_effect = LookupFailure('rate_limited', '合成限流', '2099-01-01T00:00:00+00:00')
            failed = await self.search({'query': 'public synthetic', 'force': True})
            self.assertEqual(failed['search']['status'], 'rate_limited')
            self.assertEqual(failed['search']['last_success_at'], first['search']['last_success_at'])
            self.assertEqual(len(failed['rows']), 1)
            await self.search({'query': 'public synthetic', 'force': True})
            other = await self.search({'query': 'other', 'page': 2, 'force': True})
            self.assertEqual(other['search']['status'], 'rate_limited')
            self.assertEqual(other['rows'], [])
            self.assertEqual(remote.await_count, 2)
            committed = await self.client.post(self.base + '/imports/commit', json={'preview_id': failed['preview_id'], 'selected': [{'candidate_id': '1', 'decision': 'new'}]})
            self.assertEqual(committed.json()['counts']['added'], 1)

    async def test_timeout_stale_cache_and_explicit_retry(self):
        with patch('website.research_openalex.query_openalex', new_callable=AsyncMock, return_value=RESULT) as remote:
            first = await self.search()
            with patch('website.research_search.time') as clock:
                clock.monotonic.return_value = 10**12
                remote.side_effect = LookupFailure('timeout', '合成超时')
                stale = await self.search()
            self.assertEqual(stale['search']['status'], 'timeout')
            self.assertTrue(stale['search']['cache_stale'])
            self.assertEqual(stale['search']['last_success_at'], first['search']['last_success_at'])
            remote.side_effect = None
            recovered = await self.search({'query': 'public synthetic', 'force': True})
            self.assertEqual(recovered['search']['status'], 'success')
            self.assertIsNone(recovered['search']['error'])

    async def test_permissions_validation_before_network(self):
        with patch('website.research_openalex.query_openalex', new_callable=AsyncMock) as remote:
            for values in ({'query': ''}, {'query': 'x', 'year': '2024'}, {'query': 'x', 'open_access': 1}, {'query': 'x', 'page': True}, {'query': 'x', 'force': 'yes'}):
                await self.search(values, 400)
            self.client.headers.pop('X-CSRF-Token')
            await self.search(status=403)
            remote.assert_not_awaited()

    async def test_network_wait_does_not_hold_workbench_lock_and_duplicate_query_is_busy(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def wait(*args, **kwargs):
            started.set()
            await release.wait()
            return RESULT

        with patch('website.research_openalex.query_openalex', side_effect=wait):
            task = asyncio.create_task(self.search())
            try:
                await asyncio.wait_for(started.wait(), 2)
                busy = await self.search()
                self.assertEqual(busy['search']['status'], 'busy')
                response = await asyncio.wait_for(self.client.post(self.base + '/works', json={'title': '检索中仍可本地保存'}), 2)
                self.assertEqual(response.status_code, 200)
            finally:
                release.set()
                await task

    async def test_search_ris_same_doi_two_pdf_versions_and_link_retry(self):
        with patch('website.research_openalex.query_openalex', new_callable=AsyncMock, return_value=RESULT):
            preview = await self.search()
        committed = await self.client.post(self.base + '/imports/commit', json={'preview_id': preview['preview_id'], 'selected': [{'candidate_id': '1', 'decision': 'new'}]})
        self.assertEqual(committed.status_code, 200)
        ris = b'TY  - JOUR\nTI  - Same DOI from synthetic RIS\nDO  - 10.1234/TEST\nDB  - RIS source\nER  -\n'
        preview = (await self.client.post(self.base + '/imports/ris/preview', content=ris)).json()
        self.assertIsNotNone(preview['rows'][0]['duplicate'])
        target = preview['rows'][0]['duplicate']
        merged = await self.client.post(self.base + '/imports/commit', json={'preview_id': preview['preview_id'], 'selected': [{'candidate_id': '1', 'decision': 'merge', 'target_work_id': target['id'], 'target_version': target['version']}]})
        self.assertEqual(merged.json()['counts']['merged'], 1)
        works = (await self.client.get(self.base + '/overview')).json()['works']
        self.assertEqual(len(works), 1)
        work = works[0]
        for index in (1, 2):
            with pymupdf.open() as pdf:
                pdf.new_page().insert_text((72, 72), f'Synthetic source edition {index}')
                raw = pdf.tobytes()
            response = await self.client.post(f'/api/jobs/{self.jid}/files?kind=pdf&name=edition-{index}.pdf', content=raw)
            self.assertEqual(response.status_code, 200, response.text)
            source = response.json()['job']['sources'][-1]
            url = self.base + '/works/' + work['id'] + '/files'
            failed = await self.client.post(url, json={'source_id': source['id'], 'version': 0})
            self.assertEqual(failed.status_code, 409)
            linked = await self.client.post(url, json={'source_id': source['id'], 'version': work['version']})
            self.assertEqual(linked.status_code, 200, linked.text)
            work = linked.json()['work']
            repeated = await self.client.post(url, json={'source_id': source['id'], 'version': 0})
            self.assertEqual(repeated.json()['work']['version'], work['version'])
        self.assertEqual(len(work['files']), 2)
        self.assertNotEqual(work['files'][0]['file_sha256'], work['files'][1]['file_sha256'])
        self.assertEqual(len(work['provenance']), 2)
        app2 = create_app(data_dir=self.temp.name, base_url='http://testserver')
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url='http://testserver', cookies=self.client.cookies) as other:
                saved = (await other.get(self.base + '/overview')).json()['works']
                self.assertEqual(saved, [work])
        finally:
            app2.state.service.notes.close()

    async def test_malformed_nested_metadata_is_row_error_not_server_error(self):
        with patch('website.research_openalex.query_openalex', new_callable=AsyncMock, return_value={**RESULT, 'items': [{**WORK, 'authorships': [None]}, WORK]}) as remote:
            result = await self.search()
            self.assertTrue(result['rows'][0]['errors'])
            self.assertEqual(result['rows'][1]['errors'], [])
            remote.return_value = {**RESULT, 'items': [], 'total': 0, 'has_more': False}
            empty = await self.search({'query': 'empty'})
            self.assertEqual(empty['search']['status'], 'success')
            self.assertEqual(empty['rows'], [])
            self.assertEqual(empty['search']['total'], 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)

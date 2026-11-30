import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['SITE_NOTES_AI_ENABLED'] = 'false'
import httpx
from website.app import create_app


class ImportTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(dir='D:/CodexWork/tmp/zhiju-v06-test')
        self.app = create_app(data_dir=self.temp.name, base_url='http://testserver')
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver', headers={'Origin': 'http://testserver'})
        reg = await self.client.post('/api/auth/register', json={'username': 'import_synthetic', 'password': 'Synthetic-Pass-12345', 'display_name': '合成导入者'})
        self.assertEqual(reg.status_code, 201, reg.text)
        self.client.headers['X-CSRF-Token'] = reg.json()['csrf_token']
        job = await self.client.post('/api/jobs', json={'title': '题录预览合成测试'})
        self.jid = job.json()['job']['id']
        self.base = f'/api/jobs/{self.jid}/research'

    async def asyncTearDown(self):
        await self.client.aclose()
        self.app.state.service.notes.close()
        self.temp.cleanup()

    async def post(self, suffix, values, status=200):
        response = await self.client.post(self.base + suffix, json=values)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    async def preview(self, items):
        return await self.post('/imports/manual/preview', {'items': items})

    async def commit(self, preview, selections=None, status=200):
        if selections is None:
            selections = [{'candidate_id': row['candidate_id'],
                           'decision': 'merge' if row['duplicate'] else 'identity' if row.get('batch_duplicates') else 'new',
                           **({'target_work_id': row['duplicate']['id'], 'target_version': row['duplicate']['version']} if row['duplicate'] else {})}
                          for row in preview['rows'] if not row['errors']]
        return await self.post('/imports/commit', {'preview_id': preview['preview_id'], 'selected': selections}, status)

    async def works(self):
        return (await self.client.get(self.base + '/overview')).json()['works']

    async def test_preview_is_lazy_selected_commit_and_duplicate_retry(self):
        preview = await self.preview([{'title': '中文题名', 'authors': ['甲', '乙'], 'doi': ' DOI: 10.1234/AbC(1) '}, {'title': '尚不收藏'}])
        self.assertFalse(list(Path(self.temp.name).rglob('research.sqlite3')))
        self.assertEqual(preview['rows'][0]['metadata']['doi'], '10.1234/abc(1)')
        chosen = [{'candidate_id': preview['rows'][0]['candidate_id'], 'decision': 'new'}]
        result = await self.commit(preview, chosen)
        self.assertEqual(result['counts'], {'added': 1, 'merged': 0, 'skipped': 1, 'failed': 0})
        repeated = await self.commit(preview, chosen)
        self.assertEqual(repeated['counts']['added'], 0)
        works = await self.works()
        self.assertEqual(len(works), 1)
        self.assertEqual(works[0]['version'], 1)
        self.assertEqual(works[0]['files'], [])
        self.assertEqual(works[0]['doi_original'], 'DOI: 10.1234/AbC(1)')
        self.assertEqual(len(works[0]['provenance']), 1)

    async def test_manual_edits_survive_new_source_metadata(self):
        work = (await self.post('/works', {'title': '人工订正', 'authors': ['作者甲'], 'doi': '10.1234/same'}))['work']
        preview = await self.preview([{'title': '另一条题录', 'authors': ['作者乙'], 'doi': 'https://doi.org/10.1234/SAME'}])
        row = preview['rows'][0]
        self.assertEqual(row['duplicate']['id'], work['id'])
        self.assertTrue(any(item['field'] == 'title' for item in row['conflicts']))
        result = await self.commit(preview)
        self.assertEqual(result['counts']['merged'], 1)
        saved = (await self.works())[0]
        self.assertEqual(saved['title'], '人工订正')
        self.assertEqual(saved['authors'], ['作者甲'])
        self.assertEqual(len(saved['provenance']), 2)
        self.assertEqual(saved['history'][0]['title'], '人工订正')

    async def test_no_doi_similar_titles_and_editions_are_not_automerged(self):
        preview = await self.preview([{'title': '研究方法论', 'authors': ['甲'], 'edition': '第一版'}, {'title': '研究方法论', 'authors': ['乙'], 'edition': '第二版'}])
        self.assertEqual((await self.commit(preview))['counts']['added'], 2)
        next_preview = await self.preview([{'title': '研究方法论修订版', 'authors': ['丙']}])
        self.assertIsNone(next_preview['rows'][0]['duplicate'])
        self.assertTrue(next_preview['rows'][0]['similar'])
        await self.commit(next_preview)
        self.assertEqual(len(await self.works()), 3)
        await self.commit(await self.preview([{'title': '研究方法论', 'authors': ['甲'], 'edition': '第一版'}]))
        self.assertEqual(len(await self.works()), 3)

    async def test_invalid_rows_and_dangerous_urls_are_not_imported(self):
        preview = await self.preview([{'title': '有效', 'urls': ['javascript:alert(1)', 'https://example.org/paper', 'file:///D:/private.pdf']}, {'title': ''}, {'title': '坏 DOI', 'doi': '10.1234/a\x7f'}])
        self.assertEqual(preview['rows'][0]['metadata']['urls'], ['https://example.org/paper'])
        self.assertTrue(preview['rows'][0]['warnings'])
        result = await self.commit(preview)
        self.assertEqual(result['counts'], {'added': 1, 'merged': 0, 'skipped': 0, 'failed': 2})
        self.assertEqual(len(await self.works()), 1)

    async def test_preview_cannot_be_forged_or_used_by_other_project(self):
        preview = await self.preview([{'title': '仅授权此项目'}])
        await self.post('/imports/commit', {'preview_id': preview['preview_id'], 'selected': [{'candidate_id': 'forged'}]}, 400)
        other = (await self.client.post('/api/jobs', json={'title': '另稿'})).json()['job']['id']
        response = await self.client.post(f'/api/jobs/{other}/research/imports/commit', json={'preview_id': preview['preview_id'], 'selected': []})
        self.assertEqual(response.status_code, 404)
        with patch('website.research_imports.time') as clock:
            clock.monotonic.return_value = 10**12
            await self.commit(preview, status=409)
        self.assertEqual(await self.works(), [])

    async def test_stale_target_prevents_entire_batch_write(self):
        work = (await self.post('/works', {'title': '先前题名', 'doi': '10.1234/version'}))['work']
        preview = await self.preview([{'title': '同 DOI 外来题录', 'doi': work['doi']}, {'title': '不能部分提交'}])
        await self.post('/works/' + work['id'], {'title': '另窗订正', 'doi': work['doi'], 'version': work['version']})
        await self.commit(preview, status=409)
        self.assertEqual(len(await self.works()), 1)
        self.assertEqual((await self.works())[0]['title'], '另窗订正')

    async def test_original_source_id_survives_metadata_changes_without_doi(self):
        await self.commit(await self.preview([{'title': '原题名', 'source_id': 'record-42', 'source_name': '合成书目库'}]))
        preview = await self.preview([{'title': '供应方更改的题名', 'source_id': 'record-42', 'source_name': '合成书目库'}])
        self.assertIsNotNone(preview['rows'][0]['duplicate'])
        await self.commit(preview)
        works = await self.works()
        self.assertEqual(len(works), 1)
        self.assertEqual(works[0]['title'], '原题名')
        self.assertEqual(len(works[0]['provenance']), 2)

    async def test_edit_work_preserves_edition_and_validates_metadata_consistently(self):
        work = (await self.post('/works', {'title': '原题名', 'authors': ['甲'], 'edition': '第一版', 'urls': ['https://example.org/source']}))['work']
        self.assertEqual(work['edition'], '第一版')
        self.assertEqual(work['urls'], ['https://example.org/source'])
        await self.post('/works/' + work['id'], {'title': '订正后', 'authors': [], 'edition': '第二版', 'version': work['version']})
        saved = (await self.works())[0]
        self.assertIn('authors', saved['manual_fields'])
        self.assertEqual(saved['authors'], [])
        await self.post('/works', {'title': '坏 DOI', 'doi': '10.1234/a\u007f'}, 400)

    async def test_permissions_run_before_ris_body_and_commit(self):
        preview = await self.preview([{'title': '权限测试'}])
        old_token = self.client.headers.pop('X-CSRF-Token')
        response = await self.client.post(self.base + '/imports/ris/preview', content=b'TY  - JOUR\nTI  - test\nER  -\n')
        self.assertEqual(response.status_code, 403)
        await self.commit(preview, status=403)
        self.client.headers['X-CSRF-Token'] = old_token
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver', headers={'Origin': 'http://testserver'}) as other:
            self.assertEqual((await other.post(self.base + '/imports/manual/preview', json={'items': []})).status_code, 401)
            reg = await other.post('/api/auth/register', json={'username': 'second_importer', 'password': 'Synthetic-Pass-12345', 'display_name': '另一合成用户'})
            other.headers['X-CSRF-Token'] = reg.json()['csrf_token']
            own = (await other.post('/api/jobs', json={'title': '其他账户项目'})).json()['job']['id']
            response = await other.post(f'/api/jobs/{own}/research/imports/commit', json={'preview_id': preview['preview_id'], 'selected': []})
            self.assertEqual(response.status_code, 404)
        self.assertEqual(await self.works(), [])

    async def test_explicit_similar_merge_requires_version_and_same_project(self):
        work = (await self.post('/works', {'title': '已有中文书目'}))['work']
        preview = await self.preview([{'title': '已有中文书目修订', 'authors': ['作者']}])
        choice = {'candidate_id': preview['rows'][0]['candidate_id'], 'decision': 'merge', 'target_work_id': work['id']}
        await self.commit(preview, [choice], 409)
        result = await self.commit(preview, [{**choice, 'target_version': work['version']}])
        self.assertEqual(result['counts']['merged'], 1)
        self.assertEqual(len(await self.works()), 1)

    async def ris(self, raw, encoding='auto', status=200):
        response = await self.client.post(self.base + '/imports/ris/preview', params={'encoding': encoding}, content=raw)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    async def test_ris_http_partial_rows_cancel_and_repeat(self):
        good = 'TY  - BOOK\nTI  - 中文研究史\nAU  - 张三\nAU  - 李四\nET  - 第二版\nID  - A42\nDB  - 合成书目\nER  -\n'
        raw = (good + 'TY  - JOUR\nAU  - 无题名\nER  -\n' + good.replace('中文研究史', '待确认条目').replace('A42', 'A43')).encode()
        preview = await self.ris(raw)
        self.assertEqual(len(preview['rows']), 3)
        self.assertEqual(preview['rows'][0]['metadata']['authors'], ['张三', '李四'])
        self.assertEqual(preview['rows'][1]['line_start'], 9)
        self.assertTrue(preview['rows'][1]['errors'])
        await self.commit(preview, [])
        self.assertFalse(list(Path(self.temp.name).rglob('research.sqlite3')))
        result = await self.commit(preview, [{'candidate_id': '1', 'decision': 'new'}])
        self.assertEqual(result['counts'], {'added': 1, 'merged': 0, 'skipped': 1, 'failed': 1})
        repeated = await self.commit(await self.ris(good.encode()))
        self.assertEqual(repeated['counts']['skipped'], 1)
        saved = (await self.works())[0]
        self.assertEqual(saved['edition'], '第二版')
        self.assertEqual(saved['version'], 1)
        self.assertEqual(saved['provenance'][0]['source'], 'ris')
        self.assertEqual(saved['provenance'][0]['source_id'], 'A42')

    async def test_ris_http_encoding_limits_and_private_fields(self):
        text = 'TY  - BOOK\nTI  - 中文书目\nAB  - PRIVATE_ABSTRACT\nL1  - D:/PRIVATE_FILE.pdf\nER  -\n'
        await self.ris(text.encode('gb18030'), status=400)
        for raw, encoding in ((text.encode('gb18030'), 'gb18030'), (text.encode('utf-16'), 'auto')):
            preview = await self.ris(raw, encoding)
            self.assertEqual(preview['rows'][0]['metadata']['title'], '中文书目')
            self.assertNotIn('PRIVATE_', json.dumps(preview))
        with patch.dict(os.environ, {'SITE_RIS_MAX_BYTES': '30'}):
            await self.ris(text.encode(), status=413)
        with patch.dict(os.environ, {'SITE_RIS_MAX_RECORDS': '1'}):
            await self.ris((text * 2).encode(), status=400)
        self.assertFalse(list(Path(self.temp.name).rglob('research.sqlite3')))

    async def test_ris_merges_doi_sources_and_keeps_cleared_manual_fields(self):
        raw = 'TY  - JOUR\nTI  - 外来题名\nAU  - 外来作者\nDO  - 10.1234/SAME\nDB  - 库甲\nER  -\n'
        await self.commit(await self.ris(raw.encode()))
        saved = (await self.works())[0]
        await self.post('/works/' + saved['id'], {'title': '人工题名', 'authors': [], 'doi': saved['doi'], 'version': saved['version']})
        preview = await self.ris(raw.replace('库甲', '库乙').encode())
        self.assertEqual(preview['rows'][0]['duplicate']['id'], saved['id'])
        self.assertEqual((await self.commit(preview))['counts']['merged'], 1)
        saved = (await self.works())[0]
        self.assertEqual(saved['title'], '人工题名')
        self.assertEqual(saved['authors'], [])
        self.assertEqual(len(saved['provenance']), 3)
        self.assertEqual(len(await self.works()), 1)

    async def test_source_doi_conflict_isolated_per_row(self):
        raw = 'TY  - JOUR\nTI  - 第一条\nID  - fixed\nDB  - 同库\nDO  - 10.1234/first\nER  -\n'
        await self.commit(await self.ris(raw.encode()))
        preview = await self.ris((raw.replace('10.1234/first', '10.1234/other') + 'TY  - BOOK\nTI  - 不受影响\nER  -\n').encode())
        self.assertTrue(preview['rows'][0]['errors'])
        self.assertEqual(preview['rows'][1]['errors'], [])
        result = await self.commit(preview)
        self.assertEqual(result['counts'], {'added': 1, 'merged': 0, 'skipped': 0, 'failed': 1})
        self.assertEqual(len(await self.works()), 2)

    async def test_new_identity_created_after_preview_requires_new_confirmation(self):
        preview = await self.preview([{'title': '外部题名', 'doi': '10.1234/new'}])
        await self.post('/works', {'title': '另一窗口刚登记', 'doi': '10.1234/new'})
        await self.commit(preview, status=409)
        saved = (await self.works())[0]
        self.assertEqual(saved['version'], 1)
        self.assertEqual(len(saved['provenance']), 1)

    async def test_batch_doi_conflicts_visible_before_confirmation(self):
        preview = await self.preview([{'title': '第一题名', 'authors': ['甲'], 'doi': '10.1234/batch'}, {'title': '第二题名', 'authors': ['乙'], 'doi': '10.1234/batch'}])
        row = preview['rows'][1]
        self.assertTrue(row['warnings'])
        self.assertEqual({item['field'] for item in row['conflicts']}, {'title', 'authors'})
        self.assertIn('1', ' '.join(row['warnings']))
        result = await self.commit(preview)
        self.assertEqual(result['counts']['added'], 1)
        self.assertEqual(result['counts']['merged'], 1)

    async def test_nonmerge_batch_choice_rolls_back_instead_of_merging(self):
        preview = await self.preview([{'title': '原题名', 'authors': ['甲'], 'doi': '10.5555/batch-semantic'}, {'title': '冲突题名', 'authors': ['乙'], 'doi': '10.5555/batch-semantic'}])
        choices = [{'candidate_id': row['candidate_id'], 'decision': 'new'} for row in preview['rows']]
        await self.commit(preview, choices, 409)
        self.assertEqual(await self.works(), [])
        choices = [{**choice, 'decision': 'identity'} for choice in choices]
        result = await self.commit(preview, choices)
        self.assertEqual(result['counts'], {'added': 1, 'merged': 1, 'skipped': 0, 'failed': 0})
        saved = await self.works()
        self.assertEqual(saved[0]['title'], '原题名')
        self.assertEqual(saved[0]['authors'], ['甲'])
        self.assertEqual(len(saved[0]['provenance']), 2)
        repeated = await self.commit(preview, choices)
        self.assertEqual(repeated['counts']['skipped'], 2)
        self.assertEqual(await self.works(), saved)

    async def test_batch_identity_is_visible_on_both_candidates(self):
        preview = await self.preview([{'title': '题名甲', 'doi': '10.5555/paired'}, {'title': '题名乙', 'doi': '10.5555/paired'}])
        self.assertEqual(preview['rows'][0].get('batch_duplicates'), [{'candidate_id': '2', 'index': 2, 'title': '题名乙'}])
        self.assertEqual(preview['rows'][1].get('batch_duplicates'), [{'candidate_id': '1', 'index': 1, 'title': '题名甲'}])
        result = await self.commit(preview, [{'candidate_id': '2', 'decision': 'identity'}])
        self.assertEqual(result['counts'], {'added': 1, 'merged': 0, 'skipped': 1, 'failed': 0})
        self.assertEqual((await self.works())[0]['title'], '题名乙')

    async def test_import_decision_is_required_and_matches_target(self):
        preview = await self.preview([{'title': '未确认处理方式'}])
        for choice in ({'candidate_id': '1'}, {'candidate_id': '1', 'decision': 'unknown'}, {'candidate_id': '1', 'decision': 'identity'}, {'candidate_id': '1', 'decision': 'new', 'target_work_id': 'forged'}):
            await self.commit(preview, [choice], 400)
        await self.commit(preview, [{'candidate_id': '1', 'decision': 'merge'}], 400)
        self.assertEqual(await self.works(), [])

    async def test_known_duplicate_cannot_be_submitted_as_new(self):
        work = (await self.post('/works', {'title': '人工题名', 'doi': '10.5555/existing'}))['work']
        preview = await self.preview([{'title': '外来题名', 'doi': work['doi']}])
        await self.commit(preview, [{'candidate_id': '1', 'decision': 'new'}], 409)
        self.assertEqual(await self.works(), [work])
        result = await self.commit(preview, [{'candidate_id': '1', 'decision': 'merge', 'target_work_id': work['id'], 'target_version': work['version']}])
        self.assertEqual(result['counts']['merged'], 1)
        self.assertEqual((await self.works())[0]['title'], work['title'])

    async def test_merged_source_metadata_and_adoption_survive_cache_clear(self):
        await self.commit(await self.preview([{'title': '初始题名', 'doi': '10.1234/provenance'}]))
        incoming = {'title': '来源乙题名', 'authors': ['作者乙'], 'doi': '10.1234/provenance', 'urls': ['https://example.org/second']}
        await self.commit(await self.preview([incoming]))
        self.app.state.research_imports.clear()
        saved = (await self.works())[0]
        provenance = saved['provenance'][-1]
        self.assertEqual(provenance['metadata']['title'], incoming['title'])
        self.assertEqual(provenance['metadata']['authors'], incoming['authors'])
        self.assertEqual(provenance['metadata']['urls'], incoming['urls'])
        self.assertEqual(provenance['adopted_fields'], [])
        edited = await self.post('/works/' + saved['id'], {'title': '作者订正', 'doi': saved['doi'], 'version': saved['version']})
        self.assertEqual(edited['work']['provenance'][-1]['metadata']['title'], '作者订正')
        self.assertIn('title', edited['work']['provenance'][-1]['adopted_fields'])

    async def test_first_write_capacity_failure_leaves_no_database(self):
        service = self.app.state.service
        service.storage_limit = sum(path.stat().st_size for path in service.root.rglob('*') if path.is_file())
        preview = await self.preview([{'title': '不能在满额时创建库'}])
        await self.commit(preview, status=400)
        self.assertFalse(list(Path(self.temp.name).rglob('research.sqlite3')))
        self.assertEqual(await self.works(), [])
        service.storage_limit += 1024 * 1024
        self.assertEqual((await self.commit(preview))['counts']['added'], 1)

    async def test_restart_repreview_is_idempotent_and_capacity_rolls_back(self):
        items = [{'title': '无 DOI 可重试'}, {'title': '第二个'}]
        preview = await self.preview(items)
        with patch.dict(os.environ, {'SITE_RESEARCH_MAX_RECORDS': '1'}):
            await self.commit(preview, status=400)
        self.assertEqual(await self.works(), [])
        await self.commit(preview)
        self.app.state.research_imports.clear()
        await self.commit(preview, status=409)
        result = await self.commit(await self.preview(items))
        self.assertEqual(result['counts']['added'], 0)
        self.assertEqual(len(await self.works()), 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)

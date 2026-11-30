import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['SITE_NOTES_AI_ENABLED'] = 'false'
import httpx
import pymupdf
from website.app import create_app


class ResearchTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get('ZHIJU_TEST_ROOT', 'D:/CodexWork/tmp/zhiju-v06-test'))
        self.app = create_app(data_dir=self.temp.name, base_url='http://testserver')
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver', headers={'Origin': 'http://testserver'})
        reg = await self.client.post('/api/auth/register', json={'username': 'research_test', 'password': 'Synthetic-Pass-12345', 'display_name': '合成研究者'})
        self.assertEqual(reg.status_code, 201)
        self.client.headers['X-CSRF-Token'] = reg.json()['csrf_token']
        job = await self.client.post('/api/jobs', json={'title': '离线研究'})
        self.jid = job.json()['job']['id']
        self.base = f'/api/jobs/{self.jid}/research'

    async def asyncTearDown(self):
        await self.client.aclose()
        self.app.state.service.notes.close()
        self.temp.cleanup()

    async def post(self, path, data, status=200):
        result = await self.client.post(self.base + path, json=data)
        self.assertEqual(result.status_code, status, result.text)
        return result.json()

    async def upload(self):
        with pymupdf.open() as pdf:
            p = pdf.new_page()
            p.insert_text((72, 72), 'A repeated sentence. A repeated sentence.')
            self.pdf = pdf.tobytes()
        r = await self.client.post(f'/api/jobs/{self.jid}/files?kind=pdf&name=synthetic.pdf', content=self.pdf, headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()['job']['sources'][0]

    async def test_empty_read_is_lazy_and_health_preserved(self):
        r = await self.client.get(self.base + '/overview')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['claims'], [])
        self.assertFalse(list(Path(self.temp.name).rglob('research.sqlite3')))
        self.assertTrue((await self.client.get('/api/health')).json()['ok'])

    async def test_claim_persists_and_rejects_stale_update(self):
        claim = (await self.post('/claims', {'text': '初稿论点'}))['claim']
        updated = (await self.post('/claims/' + claim['id'], {'version': 1, 'text': '订正论点'}))['claim']
        self.assertEqual(updated['version'], 2)
        await self.post('/claims/' + claim['id'], {'version': 1, 'text': '迟到'}, 409)
        app2 = create_app(data_dir=self.temp.name, base_url='http://testserver')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url='http://testserver', cookies=self.client.cookies) as second:
            result = (await second.get(self.base + '/overview')).json()
            self.assertEqual(result['claims'][0]['text'], '订正论点')
        app2.state.service.notes.close()

    async def test_offline_evidence_claim_version_and_scope(self):
        s = await self.upload()
        work = (await self.post('/works', {'title': '合成来源', 'doi': 'https://doi.org/10.1234/TEST'}))['work']
        await self.post('/works/' + work['id'] + '/files', {'source_id': s['id'], 'version': work['version']})
        evidence = (await self.post('/evidence', {'work_id': work['id'], 'source_id': s['id'], 'excerpt': 'A repeated sentence.', 'segments': [{'pdf_page': 1, 'start': 21, 'end': 41, 'offset_unit': 'utf16', 'text': 'A repeated sentence.'}], 'text_origin': 'verbatim'}))['evidence']
        self.assertEqual(evidence['file_sha256'], hashlib.sha256(self.pdf).hexdigest())
        self.assertEqual(evidence['segments'][0]['start'], 21)
        self.assertIsNone(evidence['segments'][0]['printed_page'])
        claim = (await self.post('/claims', {'text': '论点一'}))['claim']
        await self.post('/relations', {'claim_id': claim['id'], 'evidence_id': evidence['id'], 'claim_version': 1, 'evidence_version': 1, 'role': 'support', 'reason': '逐字材料支持'})
        await self.post('/claims/' + claim['id'], {'version': claim['version'], 'text': '论点修改'})
        await self.post('/claims/' + claim['id'], {'version': claim['version'], 'text': '迟到表单'}, 409)
        overview = (await self.client.get(self.base + '/overview')).json()
        self.assertTrue(overview['relations'][0]['needs_recheck'])
        self.assertEqual(len(overview['claims'][0]['history']), 1)
        other = (await self.client.post('/api/jobs', json={'title': '另一个项目'})).json()['job']['id']
        response = await self.client.post(f'/api/jobs/{other}/research/relations', json={'claim_id': claim['id'], 'evidence_id': evidence['id'], 'claim_version': 1, 'evidence_version': 1, 'role': 'support', 'reason': '越界'})
        self.assertEqual(response.status_code, 404)

    async def test_mapping_pdf_only_and_evidence_recheck(self):
        s = await self.upload()
        work = (await self.post('/works', {'title': '合成来源'}))['work']
        await self.post('/works/' + work['id'] + '/files', {'source_id': s['id'], 'version': 1})
        await self.post('/evidence', {'work_id': work['id'], 'source_id': s['id'], 'segments': [{'pdf_page': 1, 'start': 0, 'end': 20, 'text': 'A repeated sentence.'}]})
        r = await self.client.post(f'/api/jobs/{self.jid}/sources/{s["id"]}/pages', json={'pdf_page': 1, 'printed_page': 'xii', 'edition_confirmed': True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotEqual(r.json()['job']['status'], 'running')
        data = (await self.client.get(self.base + '/overview')).json()
        self.assertIn('印刷页映射变化', data['evidence'][0]['recheck_reasons'][0])
        self.assertIsNone(data['evidence'][0]['segments'][0]['printed_page'])

    async def test_unlink_can_be_reactivated_with_history(self):
        s = await self.upload()
        w = (await self.post('/works', {'title': '合成来源'}))['work']
        await self.post('/works/' + w['id'] + '/files', {'source_id': s['id'], 'version': 1})
        evidence = (await self.post('/evidence', {'work_id': w['id'], 'source_id': s['id'], 'segments': [{'pdf_page': 1, 'start': 0, 'end': 20, 'text': 'A repeated sentence.'}]}))['evidence']
        claim = (await self.post('/claims', {'text': '论点'}))['claim']
        values = {'claim_id': claim['id'], 'evidence_id': evidence['id'], 'claim_version': 1, 'evidence_version': 1, 'role': 'support', 'reason': '原文支持'}
        relation = (await self.post('/relations', values))['relation']
        removed = (await self.post('/relations/' + relation['id'] + '/remove', {'version': 1}))['relation']
        renewed = (await self.post('/relations/' + relation['id'], {**values, 'version': removed['version']}))['relation']
        self.assertFalse(renewed['removed'])
        self.assertEqual(len(renewed['history']), 2)

    async def test_repeated_candidates_and_forged_offsets(self):
        s = await self.upload()
        result = await self.post('/evidence/preview', {'source_id': s['id'], 'pdf_page': 1, 'excerpt': 'A repeated sentence.'})
        self.assertEqual([c['start'] for c in result['candidates']], [0, 21])
        w = (await self.post('/works', {'title': '无 DOI 来源'}))['work']
        await self.post('/works/' + w['id'] + '/files', {'source_id': s['id'], 'version': 1})
        base = {'work_id': w['id'], 'source_id': s['id']}
        await self.post('/evidence', {**base, 'segments': [{'pdf_page': 1, 'text': 'A repeated sentence.'}]}, 400)
        await self.post('/evidence', {**base, 'segments': [{'pdf_page': 1, 'start': 1, 'end': 21, 'text': 'A repeated sentence.'}]}, 400)
        await self.post('/evidence', {**base, 'file_sha256': '0' * 64, 'segments': [result['candidates'][0]]}, 400)
        first = (await self.post('/evidence', {**base, 'segments': [result['candidates'][1]]}))['evidence']
        again = (await self.post('/evidence', {**base, 'segments': [result['candidates'][1]]}))['evidence']
        self.assertEqual(first['id'], again['id'])

    async def test_adjacent_pages_and_manual_transcription(self):
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((72, 72), 'First line.\nA continued sentence')
            pdf.new_page().insert_text((72, 72), 'finishes on this page.')
            pdf.new_page()
            r = await self.client.post(f'/api/jobs/{self.jid}/files?kind=pdf&name=demo-only.pdf', content=pdf.tobytes(), headers={'Content-Type': 'application/octet-stream'})
        s = r.json()['job']['sources'][0]
        w = (await self.post('/works', {'title': '演示材料，不是真实论文'}))['work']
        await self.post('/works/' + w['id'] + '/files', {'source_id': s['id'], 'version': 1})
        base = {'work_id': w['id'], 'source_id': s['id']}
        segments = [{'pdf_page': 1, 'text': 'A continued sentence'}, {'pdf_page': 2, 'text': 'finishes on this page.'}]
        evidence = (await self.post('/evidence', {**base, 'segments': segments}))['evidence']
        self.assertEqual([s['pdf_page'] for s in evidence['segments']], [1, 2])
        self.assertTrue(all(s['precision'] == 'page' and s['start'] is None for s in evidence['segments']))
        await self.post('/evidence', {**base, 'segments': list(reversed(segments))}, 400)
        manual = (await self.post('/evidence', {**base, 'text_origin': 'manual_transcription', 'segments': [{'pdf_page': 3, 'text': '手工转录演示'}], 'translation': '明确分开的翻译'}))['evidence']
        self.assertEqual(manual['text_origin'], 'manual_transcription')
        self.assertEqual(manual['translation'], '明确分开的翻译')
        self.assertEqual(manual['segments'][0]['precision'], 'page')

    async def test_stale_target_binding_and_capacity(self):
        from unittest.mock import patch
        s = await self.upload()
        w = (await self.post('/works', {'title': '来源'}))['work']
        await self.post('/works/' + w['id'] + '/files', {'source_id': s['id'], 'version': 1})
        capture = {'work_id': w['id'], 'source_id': s['id'], 'segments': [{'pdf_page': 1, 'start': 0, 'end': 20, 'text': 'A repeated sentence.'}]}
        e = (await self.post('/evidence', capture))['evidence']
        c = (await self.post('/claims', {'text': '旧论点'}))['claim']
        binding = {'claim_id': c['id'], 'evidence_id': e['id'], 'claim_version': 1, 'evidence_version': 1, 'role': 'support', 'reason': '旧窗口的判断'}
        relation = (await self.post('/relations', binding))['relation']
        await self.post('/evidence/' + e['id'], {**capture, 'version': 1, 'note': '另一窗口的新内容'})
        await self.post('/relations/' + relation['id'], {**binding, 'version': 1}, 409)
        with patch.dict(os.environ, {'SITE_RESEARCH_MAX_RECORDS': '4'}):
            await self.post('/claims', {'text': '超过记录上限'}, 400)
        data = (await self.client.get(self.base + '/overview')).json()
        self.assertEqual(len(data['claims']), 1)
        self.assertTrue(data['relations'][0]['needs_recheck'])

    async def test_overview_hashes_each_file_once(self):
        from unittest.mock import patch
        s = await self.upload()
        w = (await self.post('/works', {'title': '来源'}))['work']
        await self.post('/works/' + w['id'] + '/files', {'source_id': s['id'], 'version': 1})
        for start in (0, 21):
            await self.post('/evidence', {'work_id': w['id'], 'source_id': s['id'], 'segments': [{'pdf_page': 1, 'start': start, 'end': start + 20, 'text': 'A repeated sentence.'}]})
        import workbench
        with patch.object(workbench, 'sha256_file', wraps=workbench.sha256_file) as hasher:
            response = await self.client.get(self.base + '/overview')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(hasher.call_count, 1)

    async def test_utf16_boundaries(self):
        from website.research_evidence import codepoint_offset
        raw = '甲😀乙\n尾'
        self.assertEqual(codepoint_offset(raw, 3, 'utf16'), 2)
        self.assertEqual(codepoint_offset(raw, 4, 'utf16'), 3)
        with self.assertRaises(ValueError):
            codepoint_offset(raw, 2, 'utf16')
        with self.assertRaises(ValueError):
            codepoint_offset(raw, 99, 'utf16')
        with self.assertRaises(ValueError):
            codepoint_offset(raw, True, 'utf16')

    async def manuscript(self, sentence='第一稿论述', footnote='来源 A；来源 B。'):
        from io import BytesIO
        from zipfile import ZipFile
        from xml.sax.saxutils import escape
        body = BytesIO()
        ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
        with ZipFile(body, 'w') as archive:
            archive.writestr('word/document.xml', f'<w:document xmlns:w="{ns}"><w:body><w:p><w:r><w:t>{escape(sentence)}</w:t><w:footnoteReference w:id="1"/></w:r></w:p><w:p><w:r><w:t>尾注论述</w:t><w:endnoteReference w:id="1"/></w:r></w:p></w:body></w:document>')
            archive.writestr('word/footnotes.xml', f'<w:footnotes xmlns:w="{ns}"><w:footnote w:id="1"><w:p><w:r><w:t>{escape(footnote)}</w:t></w:r></w:p></w:footnote></w:footnotes>')
            archive.writestr('word/endnotes.xml', f'<w:endnotes xmlns:w="{ns}"><w:endnote w:id="1"><w:p><w:r><w:t>来源 A。</w:t></w:r></w:p></w:endnote></w:endnotes>')
        result = await self.client.post(f'/api/jobs/{self.jid}/files?kind=docx&name=synthetic.docx', content=body.getvalue(), headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(result.status_code, 200, result.text)
        return hashlib.sha256(body.getvalue()).hexdigest()

    async def test_manuscript_items_coverage_and_precise_reverse_lookup(self):
        word_hash = await self.manuscript()
        response = await self.client.get(self.base + '/locations')
        self.assertEqual(response.status_code, 200, response.text)
        locations = response.json()['locations']
        self.assertEqual({x['citation_id'] for x in locations}, {'n1', 'e1'})
        self.assertTrue(all(x['manuscript_sha256'] == word_hash for x in locations))
        location = next(x for x in locations if x['citation_id'] == 'n1')
        a = (await self.post('/works', {'title': '来源 A'}))['work']
        b = (await self.post('/works', {'title': '来源 B'}))['work']
        ca = (await self.post('/claims', {'text': '只使用 A 的论点'}))['claim']
        cb = (await self.post('/claims', {'text': '只使用 B 的论点'}))['claim']
        values = {'location_id': location['id'], 'work_id': a['id'], 'work_version': 1, 'checked': True, 'reason': '作者核对了 A 的用途', 'claim_links': [{'claim_id': ca['id'], 'claim_version': 1, 'evidence_versions': {}, 'role': 'background', 'evidence_ids': [], 'reason': 'A 只提供背景'}]}
        use_a = (await self.post('/uses', values))['use']
        duplicate = (await self.post('/uses', values))['use']
        self.assertEqual(use_a['id'], duplicate['id'])
        await self.post('/locations/' + location['id'] + '/scope', {'version': 0, 'total': 2}, 409)
        await self.post('/locations/' + location['id'] + '/scope', {'version': 1, 'total': 2})
        await self.post('/uses', {'location_id': location['id'], 'work_id': b['id'], 'work_version': 1, 'checked': False, 'reason': '', 'claim_links': [{'claim_id': cb['id'], 'claim_version': 1, 'evidence_versions': {}, 'role': 'support', 'evidence_ids': [], 'reason': '尚未补原页'}]})
        view = (await self.client.get(self.base + '/locations')).json()
        coverage = next(x['coverage'] for x in view['locations'] if x['id'] == location['id'])
        self.assertEqual(coverage, {'registered': 2, 'checked': 1, 'total': 2, 'scope_confirmed': True})
        reverse = (await self.client.get(self.base + '/works/' + a['id'] + '/uses')).json()
        self.assertEqual(len(reverse['uses']), 1)
        self.assertEqual([x['claim_id'] for x in reverse['uses'][0]['claim_links']], [ca['id']])
        await self.post('/claims/' + ca['id'], {'version': 1, 'text': '实质修改后的用途'})
        revised = (await self.client.get(self.base + '/locations')).json()
        self.assertTrue(next(x for x in revised['uses'] if x['id'] == use_a['id'])['needs_recheck'])
        await self.post('/uses/' + use_a['id'], {**values, 'version': 1}, 409)
        values['claim_links'][0]['claim_version'] = 2
        await self.post('/uses/' + use_a['id'], {**values, 'version': 1})
        other = (await self.client.post('/api/jobs', json={'title': '第二稿'})).json()['job']['id']
        old_jid, old_base = self.jid, self.base
        self.jid, self.base = other, f'/api/jobs/{other}/research'
        await self.manuscript('第二稿的不同论述')
        second = (await self.client.get(self.base + '/locations')).json()['locations'][0]
        self.assertNotEqual(second['id'], location['id'])
        other_work = (await self.post('/works', {'title': '第二稿来源'}))['work']
        await self.post('/uses', {**values, 'work_id': other_work['id'], 'claim_links': []}, 404)
        self.jid, self.base = old_jid, old_base

    async def test_report_snapshot_offline_integrity_and_missing_source(self):
        s = await self.upload()
        w = (await self.post('/works', {'title': '无 DOI 中文来源 <script>bad()</script>'}))['work']
        await self.post('/works/' + w['id'] + '/files', {'source_id': s['id'], 'version': 1})
        e = (await self.post('/evidence', {'work_id': w['id'], 'source_id': s['id'], 'segments': [{'pdf_page': 1, 'start': 0, 'end': 20, 'text': 'A repeated sentence.'}]}))['evidence']
        claim = (await self.post('/claims', {'text': '离线论点'}))['claim']
        await self.post('/relations', {'claim_id': claim['id'], 'evidence_id': e['id'], 'claim_version': 1, 'evidence_version': 1, 'role': 'support', 'reason': '作者说明'})
        first = (await self.post('/reports', {}))['report']
        json_url = self.base + '/reports/' + first['id'] + '/json'
        html_url = self.base + '/reports/' + first['id'] + '/html'
        json_one, html_one = await self.client.get(json_url), await self.client.get(html_url)
        self.assertEqual(json_one.status_code, 200)
        self.assertEqual(html_one.status_code, 200)
        self.assertEqual(json_one.json()['snapshot_id'], first['id'])
        self.assertIn(first['id'], html_one.text)
        self.assertNotIn('<script>', html_one.text)
        self.assertNotIn(str(Path(self.temp.name)), json_one.text)
        self.assertNotIn('file_path', json_one.text)
        await self.post('/claims/' + claim['id'], {'version': 1, 'text': '第二版论点'})
        second = (await self.post('/reports', {}))['report']
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual((await self.client.get(json_url)).content, json_one.content)
        self.assertEqual((await self.client.get(html_url)).content, html_one.content)
        from unittest.mock import patch
        from workbench import Workbench
        with patch.object(Workbench, 'source_path', side_effect=ValueError('合成材料丢失演练')):
            third = (await self.post('/reports', {}))['report']
        data = (await self.client.get(self.base + '/reports/' + third['id'] + '/json')).json()
        self.assertTrue(data['evidence'][0]['recheck_reasons'])
        self.assertEqual(data['evidence'][0]['excerpt'], e['excerpt'])

    async def test_two_excerpts_keep_one_source_item_and_selected_report_scope(self):
        await self.manuscript(footnote='来源 A；来源 B 待确认。')
        s = await self.upload()
        w = (await self.post('/works', {'title': '来源 A'}))['work']
        w = (await self.post('/works/' + w['id'] + '/files', {'source_id': s['id'], 'version': 1}))['work']
        a = (await self.post('/claims', {'text': '选入报告的论点'}))['claim']
        b = (await self.post('/claims', {'text': '未选入的独立论点_SECRET_SCOPE'}))['claim']
        evidence = []
        for start in (0, 21):
            evidence.append((await self.post('/evidence', {'work_id': w['id'], 'source_id': s['id'], 'segments': [{'pdf_page': 1, 'start': start, 'end': start + 20, 'text': 'A repeated sentence.'}]}))['evidence'])
        location = (await self.client.get(self.base + '/locations')).json()['locations'][0]
        await self.post('/locations/' + location['id'] + '/scope', {'version': 0, 'total': 2})
        links = [{'claim_id': a['id'], 'claim_version': 1, 'role': 'support', 'reason': '已核 A', 'evidence_ids': [evidence[0]['id']], 'evidence_versions': {evidence[0]['id']: 1}}, {'claim_id': b['id'], 'claim_version': 1, 'role': 'background', 'reason': '独立用途_SECRET_REASON', 'evidence_ids': [evidence[1]['id']], 'evidence_versions': {evidence[1]['id']: 1}}]
        values = {'location_id': location['id'], 'work_id': w['id'], 'work_version': w['version'], 'checked': True, 'reason': '两种用途分开保存', 'claim_links': links}
        use = (await self.post('/uses', values))['use']
        links[0]['evidence_ids'].append(evidence[1]['id'])
        links[0]['evidence_versions'][evidence[1]['id']] = 1
        await self.post('/uses/' + use['id'], {**values, 'version': 1})
        data = (await self.client.get(self.base + '/locations')).json()
        self.assertEqual(data['locations'][0]['coverage'], {'registered': 1, 'checked': 1, 'total': 2, 'scope_confirmed': True})
        unselected = (await self.post('/works', {'title': '来源 B 待确认'}))['work']
        before = (await self.client.get(self.base + '/locations')).json()
        self.assertTrue(any(candidate['work_id'] == unselected['id'] for loc in before['locations'] for candidate in loc['suggestions']))
        report = (await self.post('/reports', {'claim_ids': [a['id']], 'evidence_ids': [evidence[0]['id']], 'request_id': 'selected-scope'}))['report']
        response = await self.client.get(self.base + '/reports/' + report['id'] + '/json')
        self.assertNotIn('SECRET_SCOPE', response.text)
        self.assertNotIn('SECRET_REASON', response.text)
        self.assertNotIn(evidence[1]['id'], response.text)
        self.assertNotIn(unselected['id'], response.text)
        self.assertEqual(response.json()['locations'][0]['coverage']['checked'], 1)
        self.assertEqual((await self.post('/reports', {'claim_ids': [a['id']], 'evidence_ids': [evidence[0]['id']], 'request_id': 'selected-scope'}))['report']['id'], report['id'])
        await self.post('/reports', {'request_id': 'selected-scope'}, 409)

    async def test_withdraw_source_split_keeps_history_and_allows_re_register(self):
        await self.manuscript(footnote='来源 A；来源 B。')
        location = (await self.client.get(self.base + '/locations')).json()['locations'][0]
        work = (await self.post('/works', {'title': '来源 A'}))['work']
        claim = (await self.post('/claims', {'text': '只使用 A 的论点'}))['claim']
        values = {'location_id': location['id'], 'work_id': work['id'], 'work_version': 1, 'checked': True, 'reason': '作者核对了 A 的用途', 'claim_links': [{'claim_id': claim['id'], 'claim_version': 1, 'evidence_versions': {}, 'role': 'background', 'evidence_ids': [], 'reason': 'A 只提供背景'}]}
        await self.post('/locations/' + location['id'] + '/scope', {'version': 0, 'total': 1})
        use = (await self.post('/uses', values))['use']
        removed = (await self.post('/uses/' + use['id'] + '/remove', {'version': 1}))['use']
        self.assertTrue(removed['removed'])
        self.assertEqual(removed['version'], 2)
        await self.post('/uses/' + use['id'] + '/remove', {'version': 1}, 409)
        view = (await self.client.get(self.base + '/locations')).json()
        coverage = next(x['coverage'] for x in view['locations'] if x['id'] == location['id'])
        self.assertEqual(coverage, {'registered': 0, 'checked': 0, 'total': 1, 'scope_confirmed': True})
        kept = next(x for x in view['uses'] if x['id'] == use['id'])
        self.assertTrue(kept['removed'])
        self.assertEqual(kept['reason'], '作者核对了 A 的用途')
        revived = (await self.post('/uses', values))['use']
        self.assertEqual(revived['id'], use['id'])
        self.assertFalse(revived['removed'])
        self.assertEqual(revived['version'], 3)
        view = (await self.client.get(self.base + '/locations')).json()
        coverage = next(x['coverage'] for x in view['locations'] if x['id'] == location['id'])
        self.assertEqual(coverage, {'registered': 1, 'checked': 1, 'total': 1, 'scope_confirmed': True})
        reverse = (await self.client.get(self.base + '/works/' + work['id'] + '/uses')).json()
        self.assertEqual(len(reverse['uses']), 1)

    async def test_relation_judgement_history_is_exposed(self):
        s = await self.upload()
        work = (await self.post('/works', {'title': '合成来源'}))['work']
        await self.post('/works/' + work['id'] + '/files', {'source_id': s['id'], 'version': 1})
        evidence = (await self.post('/evidence', {'work_id': work['id'], 'source_id': s['id'], 'segments': [{'pdf_page': 1, 'start': 0, 'end': 20, 'text': 'A repeated sentence.'}]}))['evidence']
        claim = (await self.post('/claims', {'text': '论点'}))['claim']
        binding = {'claim_id': claim['id'], 'evidence_id': evidence['id'], 'claim_version': 1, 'evidence_version': 1, 'role': 'support', 'reason': '初版判断'}
        relation = (await self.post('/relations', binding))['relation']
        self.assertEqual(relation['history'], [])
        revised = (await self.post('/relations/' + relation['id'], {**binding, 'role': 'qualification', 'reason': '改判后的判断', 'version': 1}))['relation']
        self.assertEqual(revised['version'], 2)
        self.assertEqual(len(revised['history']), 1)
        self.assertEqual(revised['history'][0]['reason'], '初版判断')
        self.assertEqual(revised['history'][0]['role'], 'support')
        overview = (await self.client.get(self.base + '/overview')).json()
        stored = overview['relations'][0]
        self.assertEqual(stored['reason'], '改判后的判断')
        self.assertEqual(stored['history'][0]['reason'], '初版判断')

    async def test_selected_report_excludes_other_source_formal_review(self):
        from unittest.mock import patch
        from workbench import Workbench
        await self.manuscript()
        source = await self.upload()
        a = (await self.post('/works', {'title': '来源 A'}))['work']
        b = (await self.post('/works', {'title': '来源 B'}))['work']
        await self.post('/works/' + b['id'] + '/files', {'source_id': source['id'], 'version': 1})
        claim = (await self.post('/claims', {'text': '只导出 A 的论点'}))['claim']
        location = next(x for x in (await self.client.get(self.base + '/locations')).json()['locations'] if x['citation_id'] == 'n1')
        await self.post('/uses', {'location_id': location['id'], 'work_id': a['id'], 'work_version': 1, 'checked': False, 'reason': '', 'claim_links': [{'claim_id': claim['id'], 'claim_version': 1, 'role': 'background', 'reason': 'A 的背景用途', 'evidence_ids': [], 'evidence_versions': {}}]})
        original_view = Workbench.view
        def with_review(store, jid):
            job = original_view(store, jid)
            job['citations'] = [{'id': 'n1', 'sentence': '同一脚注使用 A 与 B', 'source_id': source['id'], 'review': {'verdict': 'pending', 'reason': 'B_ONLY_FORMAL_REVIEW'}, 'warnings': []}]
            return job
        with patch.object(Workbench, 'view', with_review):
            report = (await self.post('/reports', {'claim_ids': [claim['id']], 'evidence_ids': []}))['report']
            complete = (await self.post('/reports', {}))['report']
        for fmt in ('json', 'html'):
            self.assertNotIn('B_ONLY_FORMAL_REVIEW', (await self.client.get(self.base + '/reports/' + report['id'] + '/' + fmt)).text)
        self.assertIn('B_ONLY_FORMAL_REVIEW', (await self.client.get(self.base + '/reports/' + complete['id'] + '/json')).text)

    async def test_snapshot_failure_and_research_migration_recovery(self):
        from unittest.mock import patch
        from contextlib import closing
        claim = (await self.post('/claims', {'text': '迁移与失败回滚'}))['claim']
        database = next(Path(self.temp.name).rglob('research.sqlite3'))
        import sqlite3
        with closing(sqlite3.connect(database)) as db:
            db.execute('PRAGMA user_version=1')
        await self.post('/claims/' + claim['id'], {'text': '迁移后保存', 'version': 1})
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 3)
        with patch.dict(os.environ, {'SITE_RESEARCH_REPORT_MAX_BYTES': '1'}):
            await self.post('/reports', {}, 400)
        self.assertEqual((await self.client.get(self.base + '/reports')).json()['reports'], [])
        report = (await self.post('/reports', {}))['report']
        self.assertEqual(report['version'], 1)

    async def test_manual_locations_and_unknown_denominator(self):
        await self.manuscript()
        manual = (await self.post('/locations', {'label': '[1]', 'sentence': '手打引用句', 'note_text': '手工登记的出处', 'request_id': 'manual-demo'}))['location']
        retry = (await self.post('/locations', {'label': '[1]', 'sentence': '手打引用句', 'note_text': '手工登记的出处', 'request_id': 'manual-demo'}))['location']
        self.assertEqual(manual['id'], retry['id'])
        data = (await self.client.get(self.base + '/locations')).json()
        self.assertEqual(data['counts']['automatic'], 2)
        self.assertEqual(data['counts']['manual'], 1)
        self.assertFalse(manual['scope_confirmed'])
        w = (await self.post('/works', {'title': '手动出处'}))['work']
        await self.post('/uses', {'location_id': manual['id'], 'work_id': w['id'], 'work_version': 1, 'checked': True, 'reason': '对照了出处', 'claim_links': []})
        data = (await self.client.get(self.base + '/locations')).json()
        entry = next(x for x in data['locations'] if x['id'] == manual['id'])
        self.assertIsNone(entry['coverage']['total'])
        self.assertEqual(entry['coverage']['checked'], 1)

    async def test_publication_no_doi_and_unqueried_states(self):
        work = (await self.post('/works', {'title': '无 DOI 来源'}))['work']
        result = await self.client.get(self.base + '/works/' + work['id'] + '/updates')
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['query']['status'], 'no_doi')
        result = await self.post('/works/' + work['id'] + '/updates/refresh', {'work_version': 1})
        self.assertEqual(result['query']['status'], 'no_doi')
        work = (await self.post('/works', {'title': '公开出版案例', 'doi': '10.1038/s41586-023-05742-0'}))['work']
        result = (await self.client.get(self.base + '/works/' + work['id'] + '/updates')).json()
        self.assertEqual(result['query']['status'], 'not_queried')
        self.assertEqual(result['updates'], [])
        self.assertEqual(result['actions'], [])

    async def test_publication_notices_actions_and_selected_snapshot(self):
        from unittest.mock import AsyncMock, patch
        from website.research_store import now
        await self.manuscript()
        work = (await self.post('/works', {'title': '来源 A', 'doi': '10.1234/a'}))['work']
        locations = (await self.client.get(self.base + '/locations')).json()['locations']
        claims, uses = [], []
        for index, location in enumerate(locations):
            claim = (await self.post('/claims', {'text': f'来源 A 用途 {index}'}))['claim']
            claims.append(claim)
            uses.append((await self.post('/uses', {'location_id': location['id'], 'work_id': work['id'], 'work_version': 1,
                         'checked': True, 'reason': f'分项用途{index}', 'claim_links': [{'claim_id': claim['id'], 'claim_version': 1,
                         'role': 'background', 'reason': '限定背景', 'evidence_ids': [], 'evidence_versions': {}}]}))['use'])
        entries = [{'DOI': '10.1234/a', 'type': kind, 'source': source, 'updated': {'date-parts': [[2026, 11, 20]]}}
                   for kind, source in [('retraction', 'publisher'), ('retraction', 'Retraction Watch'), ('reinstatement', 'publisher')]]
        payload = {'items': [{'DOI': '10.1234/notice', 'title': ['公告标题'], 'update-to': entries},
                             {'DOI': '10.1234/a', 'title': ['同 DOI 更正'], 'update-to': [{'DOI': '10.1234/a', 'type': 'correction'}]},
                             {'DOI': '10.1234/other', 'update-to': [{'DOI': '10.1234/b', 'type': 'retraction'}]}],
                   'total': 3, 'complete': True, 'queried_at': now(), 'error': None}
        path = '/works/' + work['id'] + '/updates'
        with patch('website.research_external.query_crossref_updates', new=AsyncMock(return_value=payload)):
            view = await self.post(path + '/refresh', {'work_version': 1})
            self.assertEqual(view['query']['status'], 'success')
            self.assertEqual(len(view['updates']), 3)
            self.assertEqual(len(view['actions']), 6)
            notice = next(item for item in view['updates'] if item['raw_type'] == 'retraction')
            self.assertEqual(notice['sources'], ['Crossref', 'Retraction Watch', 'publisher'])
            self.assertEqual({link['claim_id'] for item in view['uses'] for link in item['claim_links']}, {c['id'] for c in claims})
            action = next(item for item in view['actions'] if item['update_id'] == notice['id'] and item['use_id'] == uses[0]['id'])
            values = {key: action[key] for key in ('update_id', 'use_id', 'version', 'update_version', 'use_version')}
            values.update(status='retained', reason='仅作为历史背景保留，并明确注明公告。')
            saved = (await self.post('/publication-actions', values))['action']
            retry = (await self.post('/publication-actions', values))['action']
            self.assertEqual(saved, retry)
            await self.post('/publication-actions', {**values, 'reason': '迟到改写'}, 409)
            refreshed = await self.post(path + '/refresh', {'work_version': 1, 'force': True})
            self.assertEqual(next(a for a in refreshed['actions'] if a['id'] == saved['id'])['reason'], saved['reason'])
            self.assertEqual(next(u for u in refreshed['updates'] if u['id'] == notice['id'])['version'], 1)
        report = (await self.post('/reports', {'claim_ids': [claims[0]['id']], 'evidence_ids': []}))['report']
        frozen = await self.client.get(self.base + '/reports/' + report['id'] + '/json')
        snapshot = frozen.json()
        self.assertEqual(len(snapshot['publication_updates']), 3)
        self.assertEqual({a['use_id'] for a in snapshot['publication_actions']}, {uses[0]['id']})
        self.assertNotIn(uses[1]['id'], frozen.text)
        self.assertEqual(snapshot['publication_queries'][0]['status'], 'success')
        await self.post('/claims/' + claims[0]['id'], {'version': 1, 'text': '实质改写用途'})
        changed = (await self.client.get(self.base + path)).json()
        self.assertTrue(next(a for a in changed['actions'] if a['id'] == saved['id'])['needs_recheck'])
        self.assertEqual(next(a for a in changed['actions'] if a['id'] == saved['id'])['reason'], saved['reason'])
        self.assertEqual((await self.client.get(self.base + '/reports/' + report['id'] + '/json')).content, frozen.content)

    async def test_publication_cache_errors_and_retry_after(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, patch
        from website.research_external import LookupFailure
        from website.research_store import now
        work = (await self.post('/works', {'title': '缓存测试', 'doi': '10.1234/cache'}))['work']
        path = '/works/' + work['id'] + '/updates/refresh'
        payload = {'items': [{'DOI': '10.1234/notice', 'update-to': [{'DOI': '10.1234/cache', 'type': 'correction'}]}],
                   'total': 1, 'complete': True, 'queried_at': now(), 'error': None}
        retry_at = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        query = AsyncMock(side_effect=[payload, LookupFailure('timeout', '合成超时'), LookupFailure('rate_limited', '合成限流', retry_at)])
        with patch('website.research_external.query_crossref_updates', new=query):
            first = await self.post(path, {'work_version': 1})
            cached = await self.post(path, {'work_version': 1})
            self.assertTrue(cached['query']['cached'])
            self.assertEqual(query.await_count, 1)
            failed = await self.post(path, {'work_version': 1, 'force': True})
            self.assertEqual(failed['query']['status'], 'timeout')
            self.assertEqual(failed['query']['last_success_at'], first['query']['last_success_at'])
            self.assertEqual(failed['updates'], first['updates'])
            limited = await self.post(path, {'work_version': 1, 'force': True})
            self.assertEqual(limited['query']['status'], 'rate_limited')
            self.assertEqual(limited['query']['retry_at'], retry_at)
            await self.post(path, {'work_version': 1, 'force': True})
            self.assertEqual(query.await_count, 3)

    async def test_publication_snapshot_replay_is_not_an_online_success(self):
        from unittest.mock import AsyncMock, patch
        work = (await self.post('/works', {'title': '快照来源', 'doi': '10.1234/snap'}))['work']
        payload = {'items': [{'DOI': '10.1234/notice', 'title': ['撤稿公告'], 'source': 'publisher',
                              'update-to': [{'DOI': '10.1234/snap', 'type': 'retraction', 'source': 'publisher'}]}],
                   'total': 1, 'complete': True, 'queried_at': '2026-11-19T15:56:57+00:00', 'error': None,
                   'source': 'snapshot',
                   'live_error': {'kind': 'timeout', 'message': '出版题录查询超时，已有记录未删除。', 'retry_at': None},
                   'snapshot': {'provider': 'Crossref', 'doi': '10.1234/snap', 'captured_at': '2026-11-19T15:56:57+00:00',
                                'request': {'url': 'https://api.crossref.org/works', 'params': {'filter': 'updates:10.1234/snap'}},
                                'file': '10.1234_snap.json'}}
        with patch('website.research_external.query_crossref_updates', new=AsyncMock(return_value=payload)):
            view = await self.post('/works/' + work['id'] + '/updates/refresh', {'work_version': 1})
        self.assertEqual(view['query']['status'], 'snapshot')
        self.assertEqual(view['query']['source'], 'snapshot')
        self.assertIsNone(view['query']['last_success_at'])
        self.assertFalse(view['query']['complete'])
        self.assertEqual(view['query']['live_error']['kind'], 'timeout')
        self.assertEqual(view['query']['error']['kind'], 'timeout')
        self.assertEqual(view['query']['snapshot']['captured_at'], '2026-11-19T15:56:57+00:00')
        self.assertEqual(len(view['updates']), 1)
        self.assertIn('本地快照（Crossref 公开响应）', view['updates'][0]['sources'])
        report = (await self.post('/reports', {}))['report']
        frozen = (await self.client.get(self.base + '/reports/' + report['id'] + '/json')).json()
        self.assertEqual(frozen['publication_queries'][0]['status'], 'snapshot')

    async def test_publication_runtime_state_survives_history_limit(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, patch
        from website.research_external import LookupFailure
        from website.research_store import now
        work = (await self.post('/works', {'title': '长期查询', 'doi': '10.1234/history'}))['work']
        path = '/works/' + work['id'] + '/updates/refresh'
        payload = {'items': [], 'total': 0, 'complete': True, 'queried_at': now(), 'error': None}
        retry_at = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        query = AsyncMock(side_effect=[payload, payload, payload, LookupFailure('rate_limited', '合成限流', retry_at)])
        with patch.dict(os.environ, {'SITE_RESEARCH_MAX_HISTORY': '2'}), patch('website.research_external.query_crossref_updates', new=query):
            for _ in range(3):
                success = await self.post(path, {'work_version': 1, 'force': True})
            limited = await self.post(path, {'work_version': 1, 'force': True})
            self.assertEqual(limited['query']['status'], 'rate_limited')
            self.assertEqual(limited['query']['retry_at'], retry_at)
            self.assertEqual(limited['query']['last_success_at'], success['query']['last_success_at'])
            self.assertLessEqual(len(limited['query']['history']), 2)
            await self.post(path, {'work_version': 1, 'force': True})
            self.assertEqual(query.await_count, 4)
            claim = (await self.post('/claims', {'text': '人工历史一'}))['claim']
            await self.post('/claims/' + claim['id'], {'text': '人工历史二', 'version': 1})
            await self.post('/claims/' + claim['id'], {'text': '人工历史三', 'version': 2})
            await self.post('/claims/' + claim['id'], {'text': '超过人工历史上限', 'version': 3}, 400)
        saved = (await self.client.get(self.base + '/overview')).json()['claims'][0]
        self.assertEqual(saved['text'], '人工历史三')
        self.assertEqual([item['text'] for item in saved['history']], ['人工历史一', '人工历史二'])

    async def test_publication_wait_releases_lock_and_rejects_changed_work(self):
        from unittest.mock import patch
        from website.research_store import now
        work = (await self.post('/works', {'title': '并发测试', 'doi': '10.1234/old'}))['work']
        started, release = asyncio.Event(), asyncio.Event()
        async def query(doi):
            started.set()
            await release.wait()
            return {'items': [], 'total': 0, 'complete': True, 'queried_at': now(), 'error': None}
        with patch('website.research_external.query_crossref_updates', new=query):
            pending = asyncio.create_task(self.client.post(self.base + '/works/' + work['id'] + '/updates/refresh', json={'work_version': 1}))
            try:
                await asyncio.wait_for(started.wait(), 1)
                await asyncio.wait_for(self.post('/claims', {'text': '网络等待期间仍可保存本地论点'}), 1)
                await self.post('/works/' + work['id'], {'title': work['title'], 'doi': '10.1234/new', 'version': 1})
            finally:
                release.set()
            result = await pending
        self.assertEqual(result.status_code, 409, result.text)
        view = (await self.client.get(self.base + '/works/' + work['id'] + '/updates')).json()
        self.assertEqual(view['query']['status'], 'not_queried')
        self.assertEqual(view['updates'], [])

    async def test_publication_late_response_does_not_replace_newer_query(self):
        from unittest.mock import patch
        from website.research_store import now
        work = (await self.post('/works', {'title': '迟到查询', 'doi': '10.1234/late'}))['work']
        started, release = asyncio.Event(), asyncio.Event()
        attempts = 0
        async def query(doi):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                started.set()
                await release.wait()
                return {'items': [{'DOI': '10.1234/late-notice', 'update-to': [{'DOI': doi, 'type': 'correction'}]}], 'total': 1, 'complete': True, 'queried_at': now(), 'error': None}
            return {'items': [], 'total': 0, 'complete': True, 'queried_at': now(), 'error': None}
        path = '/works/' + work['id'] + '/updates/refresh'
        with patch('website.research_external.query_crossref_updates', new=query):
            pending = asyncio.create_task(self.post(path, {'work_version': 1, 'force': True}))
            try:
                await asyncio.wait_for(started.wait(), 1)
                latest = await self.post(path, {'work_version': 1, 'force': True})
            finally:
                release.set()
            late = await pending
        self.assertEqual(late['query']['last_attempt_at'], latest['query']['last_attempt_at'])
        self.assertEqual(late['updates'], [])

    async def test_publication_permissions_precede_external_lookup(self):
        from unittest.mock import AsyncMock, patch
        work = (await self.post('/works', {'title': '隔离来源', 'doi': '10.1234/owned'}))['work']
        path = '/works/' + work['id'] + '/updates'
        other_job = (await self.client.post('/api/jobs', json={'title': '同账户其他稿'})).json()['job']['id']
        query = AsyncMock()
        with patch('website.research_external.query_crossref_updates', new=query):
            self.assertEqual((await self.client.get(f'/api/jobs/{other_job}/research' + path)).status_code, 404)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver',
                                         cookies=self.client.cookies, headers={'Origin': 'http://testserver'}) as second:
                self.assertEqual((await second.post(self.base + path + '/refresh', json={'work_version': 1})).status_code, 403)
                self.assertEqual((await second.post(self.base + '/publication-actions', json={})).status_code, 403)
                second.cookies.clear()
                self.assertEqual((await second.get(self.base + path)).status_code, 401)
                signup = await second.post('/api/auth/register', json={'username': 'another_researcher', 'password': 'Synthetic-Pass-12345', 'display_name': '其他合成用户'})
                self.assertEqual(signup.status_code, 201)
                second.headers['X-CSRF-Token'] = signup.json()['csrf_token']
                self.assertEqual((await second.get(self.base + path)).status_code, 404)
                self.assertEqual((await second.post(self.base + path + '/refresh', json={'work_version': 1})).status_code, 404)
                self.assertEqual((await second.post(self.base + '/publication-actions', json={})).status_code, 404)
        query.assert_not_awaited()

    async def test_claim_create_retry_is_idempotent(self):
        values = {'text': '响应丢失后重试', 'request_id': 'claim-create-1'}
        first = (await self.post('/claims', values))['claim']
        retry = (await self.post('/claims', values))['claim']
        self.assertEqual(first['id'], retry['id'])
        await self.post('/claims', {**values, 'text': '同键不同内容'}, 409)
        await self.post('/claims/' + first['id'], {'version': 1, 'text': '保存后的订正'})
        retry = (await self.post('/claims', values))['claim']
        self.assertEqual(retry['text'], '保存后的订正')
        self.assertEqual(len((await self.client.get(self.base + '/overview')).json()['claims']), 1)

    async def test_csrf_and_absent_session(self):
        no_csrf = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver', cookies=self.client.cookies, headers={'Origin': 'http://testserver'})
        try:
            self.assertEqual((await no_csrf.post(self.base + '/claims', json={'text': 'x'})).status_code, 403)
            no_csrf.cookies.clear()
            self.assertEqual((await no_csrf.get(self.base + '/overview')).status_code, 401)
        finally:
            await no_csrf.aclose()


if __name__ == '__main__':
    unittest.main(verbosity=2)

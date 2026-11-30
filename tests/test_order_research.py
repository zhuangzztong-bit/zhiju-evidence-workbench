"""Order-attached research excerpts: explicit selection, frozen snapshot, read permissions."""
import json
import os
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['SITE_NOTES_AI_ENABLED'] = 'false'
import httpx
import pymupdf
from website.app import create_app


def docx_bytes(sentence='第一稿论述', footnote='来源 A。'):
    from io import BytesIO
    from zipfile import ZipFile
    from xml.sax.saxutils import escape
    body = BytesIO()
    ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    with ZipFile(body, 'w') as archive:
        archive.writestr('word/document.xml', f'<w:document xmlns:w="{ns}"><w:body><w:p><w:r><w:t>{escape(sentence)}</w:t></w:r>'
                         f'<w:r><w:footnoteReference w:id="1"/></w:r></w:p></w:body></w:document>')
        archive.writestr('word/footnotes.xml', f'<w:footnotes xmlns:w="{ns}"><w:footnote w:id="1"><w:p><w:r>'
                         f'<w:t>{escape(footnote)}</w:t></w:r></w:p></w:footnote></w:footnotes>')
    return body.getvalue()


class OrderResearchTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get('ZHIJU_TEST_ROOT', 'D:/CodexWork/tmp/zhiju-v06-test'))
        self.app = create_app(data_dir=self.temp.name, base_url='http://testserver')
        self.service = self.app.state.service
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver',
                                        headers={'Origin': 'http://testserver'})
        reg = await self.client.post('/api/auth/register', json={'username': 'order_customer', 'password': 'Synthetic-Pass-12345',
                                                                  'display_name': '合成客户'})
        self.assertEqual(reg.status_code, 201, reg.text)
        self.client.headers['X-CSRF-Token'] = reg.json()['csrf_token']

    async def asyncTearDown(self):
        await self.client.aclose()
        self.service.notes.close()
        self.temp.cleanup()

    async def project(self):
        """Create one customer project with a manuscript, a source PDF and two excerpts."""
        job = await self.client.post('/api/jobs', json={'title': '订阅制度史研究（合成稿）'})
        self.assertEqual(job.status_code, 201, job.text)
        jid = job.json()['job']['id']
        base = f'/api/jobs/{jid}'
        word = await self.client.post(f'{base}/files?kind=docx&name=thesis.docx', content=docx_bytes(),
                                      headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(word.status_code, 200, word.text)
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((72, 72), 'Alpha excerpt sentence here.')
            page.insert_text((72, 90), 'Beta excerpt sentence here.')
            self.pdf = pdf.tobytes()
        source = await self.client.post(f'{base}/files?kind=pdf&name=source.pdf', content=self.pdf,
                                        headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(source.status_code, 200, source.text)
        sid = source.json()['job']['sources'][0]['id']
        work = (await self.client.post(f'{base}/research/works', json={'title': '合成来源', 'doi': '10.1234/ORDER',
                                                                        'authors': ['合成作者'], 'year': '2006'})).json()['work']
        link = await self.client.post(f'{base}/research/works/{work["id"]}/files', json={'source_id': sid, 'version': work['version']})
        self.assertEqual(link.status_code, 200, link.text)
        evidence = []
        for excerpt in ('Alpha excerpt sentence here.', 'Beta excerpt sentence here.'):
            preview = await self.client.post(f'{base}/research/evidence/preview', json={'source_id': sid, 'pdf_page': 1, 'excerpt': excerpt})
            self.assertEqual(preview.status_code, 200, preview.text)
            candidates = preview.json()['candidates']
            self.assertEqual(len(candidates), 1, candidates)
            created = await self.client.post(f'{base}/research/evidence', json={'work_id': work['id'], 'source_id': sid,
                                                                               'segments': [candidates[0]], 'note': '用途备注 ' + excerpt[:5]})
            self.assertEqual(created.status_code, 200, created.text)
            evidence.append(created.json()['evidence'])
        claim = (await self.client.post(f'{base}/research/claims', json={'text': '论点一'})).json()['claim']
        relation = await self.client.post(f'{base}/research/relations', json={'claim_id': claim['id'], 'evidence_id': evidence[0]['id'],
                                                                             'claim_version': 1, 'evidence_version': 1,
                                                                             'role': 'support', 'reason': '逐字材料支持'})
        self.assertEqual(relation.status_code, 200, relation.text)
        return {'jid': jid, 'base': base, 'work': work, 'source_id': sid, 'evidence': evidence, 'claim': claim}

    async def preview(self, jid, ids):
        response = await self.client.post('/api/orders/research/preview', json={'job_id': jid, 'evidence_ids': ids})
        return response

    async def submit(self, jid, research=None, brief='请核验脚注与原文的一致性。'):
        payload = {'job_id': jid, 'brief': brief, 'scope_confirmed': True}
        if research is not None:
            payload['research'] = research
        return await self.client.post('/api/orders', json=payload)

    async def operator_client(self):
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver',
                                   headers={'Origin': 'http://testserver'})
        reg = await client.post('/api/auth/register', json={'username': 'order_operator', 'password': 'Synthetic-Pass-12345',
                                                             'display_name': '合成运营者'})
        self.assertEqual(reg.status_code, 201, reg.text)
        self.service.accounts.set_role('order_operator', 'operator')
        login = await client.post('/api/auth/login', json={'username': 'order_operator', 'password': 'Synthetic-Pass-12345'})
        self.assertEqual(login.status_code, 200, login.text)
        client.headers['X-CSRF-Token'] = login.json()['csrf_token']
        return client

    async def test_preview_defaults_to_not_attached(self):
        project = await self.project()
        response = await self.preview(project['jid'], [])
        self.assertEqual(response.status_code, 200, response.text)
        preview = response.json()['preview']
        self.assertFalse(preview['attached'])
        self.assertEqual(preview['count'], 0)
        self.assertEqual(preview['items'], [])
        self.assertTrue(preview['digest'])

    async def test_submit_without_research_keeps_order_unattached(self):
        project = await self.project()
        response = await self.submit(project['jid'])
        self.assertEqual(response.status_code, 201, response.text)
        order = response.json()['order']
        self.assertIsNone(order['research'])
        detail = await self.client.get(f'/api/orders/{order["id"]}')
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertIsNone(detail.json()['order']['research'])
        download = await self.client.get(f'/api/orders/{order["id"]}/research')
        self.assertEqual(download.status_code, 404, download.text)

    async def test_attached_selection_is_frozen_into_the_order(self):
        project = await self.project()
        chosen = project['evidence'][0]
        preview = (await self.preview(project['jid'], [chosen['id']])).json()['preview']
        self.assertTrue(preview['attached'])
        self.assertEqual(preview['count'], 1)
        response = await self.submit(project['jid'], {'attached': True, 'evidence_ids': [chosen['id']], 'digest': preview['digest']})
        self.assertEqual(response.status_code, 201, response.text)
        order = response.json()['order']
        research = order['research']
        self.assertTrue(research['attached'])
        self.assertEqual(research['count'], 1)
        self.assertEqual(research['digest'], preview['digest'])
        self.assertEqual(len(research['items']), 1)
        item = research['items'][0]
        self.assertEqual(item['evidence_id'], chosen['id'])
        self.assertEqual(item['excerpt'], 'Alpha excerpt sentence here.')
        self.assertEqual(item['work']['title'], '合成来源')
        self.assertEqual(item['work']['doi'], '10.1234/order')
        self.assertEqual(item['source']['id'], project['source_id'])
        self.assertEqual(item['opinions'][0]['reason'], '逐字材料支持')
        self.assertEqual(item['opinions'][0]['claim_text'], '论点一')
        # Only the selected excerpt travels with the order.
        self.assertNotIn('Beta excerpt sentence here.', json.dumps(research, ensure_ascii=False))
        download = await self.client.get(f'/api/orders/{order["id"]}/research')
        self.assertEqual(download.status_code, 200, download.text)
        body = json.loads(download.content)
        self.assertEqual(body['count'], 1)
        self.assertEqual(body['digest'], preview['digest'])
        self.assertEqual(body['items'][0]['excerpt'], 'Alpha excerpt sentence here.')

    async def test_frozen_selection_ignores_later_customer_edits(self):
        project = await self.project()
        chosen = project['evidence'][0]
        preview = (await self.preview(project['jid'], [chosen['id']])).json()['preview']
        order = (await self.submit(project['jid'], {'attached': True, 'evidence_ids': [chosen['id']],
                                                     'digest': preview['digest']})).json()['order']
        candidates = (await self.client.post(f'{project["base"]}/research/evidence/preview',
                                             json={'source_id': project['source_id'], 'pdf_page': 1,
                                                   'excerpt': 'Alpha excerpt sentence here.'})).json()['candidates']
        edited = await self.client.post(f'{project["base"]}/research/evidence/{chosen["id"]}',
                                        json={'work_id': project['work']['id'], 'source_id': project['source_id'],
                                              'segments': [candidates[0]], 'note': '客户后来改写备注', 'version': 1})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()['evidence']['version'], 2)
        detail = (await self.client.get(f'/api/orders/{order["id"]}')).json()['order']
        self.assertEqual(detail['research']['digest'], preview['digest'])
        self.assertEqual(detail['research']['items'][0]['note'], '用途备注 Alpha')
        self.assertEqual(detail['research']['items'][0]['evidence_version'], 1)
        download = await self.client.get(f'/api/orders/{order["id"]}/research')
        self.assertEqual(download.status_code, 200, download.text)
        self.assertEqual(json.loads(download.content)['digest'], preview['digest'])

    async def test_digest_mismatch_is_rejected(self):
        project = await self.project()
        chosen = project['evidence'][0]
        preview = (await self.preview(project['jid'], [chosen['id']])).json()['preview']
        candidates = (await self.client.post(f'{project["base"]}/research/evidence/preview',
                                             json={'source_id': project['source_id'], 'pdf_page': 1,
                                                   'excerpt': 'Alpha excerpt sentence here.'})).json()['candidates']
        await self.client.post(f'{project["base"]}/research/evidence/{chosen["id"]}',
                               json={'work_id': project['work']['id'], 'source_id': project['source_id'],
                                     'segments': [candidates[0]], 'note': '预览之后的改动', 'version': 1})
        response = await self.submit(project['jid'], {'attached': True, 'evidence_ids': [chosen['id']],
                                                       'digest': preview['digest']})
        self.assertEqual(response.status_code, 409, response.text)
        listed = (await self.client.get('/api/orders')).json()['orders']
        self.assertEqual([item['job_id'] for item in listed], [])

    async def test_missing_digest_and_empty_selection_are_rejected(self):
        project = await self.project()
        chosen = project['evidence'][0]
        missing = await self.submit(project['jid'], {'attached': True, 'evidence_ids': [chosen['id']]})
        self.assertEqual(missing.status_code, 400, missing.text)
        empty = await self.submit(project['jid'], {'attached': True, 'evidence_ids': []})
        self.assertEqual(empty.status_code, 400, empty.text)
        detached = await self.submit(project['jid'], {'attached': False})
        self.assertEqual(detached.status_code, 201, detached.text)
        self.assertIsNone(detached.json()['order']['research'])

    async def test_operator_reads_excerpts_only_after_taking_the_order(self):
        project = await self.project()
        chosen = project['evidence'][0]
        preview = (await self.preview(project['jid'], [chosen['id']])).json()['preview']
        order = (await self.submit(project['jid'], {'attached': True, 'evidence_ids': [chosen['id']],
                                                     'digest': preview['digest']})).json()['order']
        operator = await self.operator_client()
        try:
            detail = await operator.get(f'/api/operator/orders/{order["id"]}')
            self.assertEqual(detail.status_code, 200, detail.text)
            masked = detail.json()['order']['research']
            self.assertTrue(masked['attached'])
            self.assertEqual(masked['count'], 1)
            self.assertEqual(masked['items'], [])
            blocked = await operator.get(f'/api/orders/{order["id"]}/research')
            self.assertEqual(blocked.status_code, 403, blocked.text)
            taken = await operator.post(f'/api/operator/orders/{order["id"]}/action', json={'action': 'take'})
            self.assertEqual(taken.status_code, 200, taken.text)
            self.assertEqual(taken.json()['order']['status'], 'in_progress')
            assigned = await operator.get(f'/api/operator/orders/{order["id"]}')
            self.assertEqual(len(assigned.json()['order']['research']['items']), 1)
            download = await operator.get(f'/api/orders/{order["id"]}/research')
            self.assertEqual(download.status_code, 200, download.text)
            self.assertEqual(json.loads(download.content)['count'], 1)
        finally:
            await operator.aclose()

    async def test_other_customer_cannot_see_the_order(self):
        project = await self.project()
        chosen = project['evidence'][0]
        preview = (await self.preview(project['jid'], [chosen['id']])).json()['preview']
        order = (await self.submit(project['jid'], {'attached': True, 'evidence_ids': [chosen['id']],
                                                     'digest': preview['digest']})).json()['order']
        other = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver',
                                  headers={'Origin': 'http://testserver'})
        try:
            reg = await other.post('/api/auth/register', json={'username': 'order_other', 'password': 'Synthetic-Pass-12345',
                                                                'display_name': '其他合成客户'})
            self.assertEqual(reg.status_code, 201, reg.text)
            other.headers['X-CSRF-Token'] = reg.json()['csrf_token']
            self.assertEqual((await other.get(f'/api/orders/{order["id"]}')).status_code, 404)
            self.assertEqual((await other.get(f'/api/orders/{order["id"]}/research')).status_code, 404)
            listed = (await other.get('/api/orders')).json()['orders']
            self.assertEqual(listed, [])
        finally:
            await other.aclose()

    async def test_excerpt_from_another_account_cannot_be_selected(self):
        project = await self.project()
        other = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver',
                                  headers={'Origin': 'http://testserver'})
        try:
            reg = await other.post('/api/auth/register', json={'username': 'order_stranger', 'password': 'Synthetic-Pass-12345',
                                                                'display_name': '陌生合成客户'})
            self.assertEqual(reg.status_code, 201, reg.text)
            other.headers['X-CSRF-Token'] = reg.json()['csrf_token']
            job = await other.post('/api/jobs', json={'title': '他人项目'})
            self.assertEqual(job.status_code, 201, job.text)
            response = await other.post('/api/orders/research/preview', json={'job_id': job.json()['job']['id'],
                                                                               'evidence_ids': [project['evidence'][0]['id']]})
            self.assertEqual(response.status_code, 400, response.text)
            self.assertIn('不属于本项目', response.json()['error'])
        finally:
            await other.aclose()

    async def test_legacy_order_without_research_field_still_works(self):
        project = await self.project()
        order = (await self.submit(project['jid'])).json()['order']
        self.assertIsNone(order['research'])
        database = Path(self.temp.name) / 'orders.sqlite3'
        with closing(sqlite3.connect(database)) as db:
            row = db.execute('SELECT record FROM service_orders WHERE id = ?', (order['id'],)).fetchone()
            record = json.loads(row[0])
            record.pop('research', None)
            db.execute('UPDATE service_orders SET record = ? WHERE id = ?', (json.dumps(record, ensure_ascii=False), order['id']))
            db.commit()
        detail = await self.client.get(f'/api/orders/{order["id"]}')
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertNotIn('research', detail.json()['order'])
        download = await self.client.get(f'/api/orders/{order["id"]}/research')
        self.assertEqual(download.status_code, 404, download.text)


if __name__ == '__main__':
    unittest.main(verbosity=2)

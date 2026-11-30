import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['SITE_NOTES_AI_ENABLED'] = 'false'
import httpx
import pymupdf
from website.app import create_app
from website.research_store import SCHEMA, MIGRATION_2, MIGRATION_3


class ResearchCapacityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get('ZHIJU_TEST_ROOT', 'D:/CodexWork/tmp/zhiju-v06-test'))
        self.app = create_app(data_dir=self.temp.name, base_url='http://testserver')
        self.service = self.app.state.service
        self.clients, self.jobs, self.stores = [], [], []
        for index in range(2):
            client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver', headers={'Origin': 'http://testserver'})
            self.clients.append(client)
            registered = await client.post('/api/auth/register', json={'username': f'capacity_{index}', 'password': 'Synthetic-Pass-12345', 'display_name': '合成容量验证'})
            self.assertEqual(registered.status_code, 201)
            client.headers['X-CSRF-Token'] = registered.json()['csrf_token']
            created = await client.post('/api/jobs', json={'title': '合成容量任务'})
            self.assertEqual(created.status_code, 201, created.text)
            self.jobs.append(created.json()['job']['id'])
            self.stores.append(self.service.store(registered.json()['user']))
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(SCHEMA + MIGRATION_2 + MIGRATION_3)
            self.db_bytes = db.execute('PRAGMA page_count').fetchone()[0] * db.execute('PRAGMA page_size').fetchone()[0]
        # Keep account WAL sidecars in the baseline instead of racing their creation during authentication.
        self.account_reader = sqlite3.connect(self.service.accounts.db_path)
        self.account_reader.execute('SELECT count(*) FROM users').fetchone()

    async def asyncTearDown(self):
        self.account_reader.close()
        for client in self.clients:
            await client.aclose()
        self.service.notes.close()
        self.temp.cleanup()

    def used(self):
        return sum(p.stat().st_size for p in self.service.root.rglob('*') if p.is_file())

    async def test_two_accounts_cannot_commit_beyond_shared_capacity(self):
        self.service.storage_limit = self.used() + self.db_bytes + 8192
        barrier = threading.Barrier(2)
        original = self.service.ensure_capacity

        def checked(incoming=0):
            original(incoming)
            try:
                barrier.wait(timeout=1)
            except threading.BrokenBarrierError:
                pass

        with patch.object(self.service, 'ensure_capacity', checked):
            results = await asyncio.gather(*[
                client.post(f'/api/jobs/{jid}/research/claims', json={'text': '合成并发论点'})
                for client, jid in zip(self.clients, self.jobs)
            ])
        self.assertEqual(sorted(r.status_code for r in results), [200, 400], {'responses': [r.text for r in results], 'used': self.used(), 'limit': self.service.storage_limit, 'allocation': self.db_bytes})
        self.assertLessEqual(self.used(), self.service.storage_limit)
        self.assertEqual(len(list(Path(self.temp.name).rglob('research.sqlite3'))), 1)

    async def test_research_write_coordinates_with_original_upload(self):
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((72, 72), 'Synthetic capacity fixture, not a real paper.')
            pdf.embfile_add('synthetic.bin', os.urandom(self.db_bytes))
            raw = pdf.tobytes()
        self.service.storage_limit = self.used() + max(self.db_bytes, len(raw)) + 8192
        entered, barrier = threading.Event(), threading.Barrier(2)
        original = self.service.ensure_capacity

        def checked(incoming=0):
            original(incoming)
            entered.set()
            try:
                barrier.wait(timeout=1)
            except threading.BrokenBarrierError:
                pass

        def upload():
            try:
                self.service._upload(self.stores[1], self.jobs[1], 'pdf', 'synthetic-capacity.pdf', raw)
                return 200
            except ValueError:
                return 400

        with patch.object(self.service, 'ensure_capacity', checked), ThreadPoolExecutor(max_workers=1, thread_name_prefix='capacity-upload') as pool:
            request = asyncio.create_task(self.clients[0].post(f'/api/jobs/{self.jobs[0]}/research/claims', json={'text': '并发上传期间的论点'}))
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            future = pool.submit(upload)
            response = await request
            upload_status = await asyncio.wrap_future(future)
        self.assertEqual(sorted([response.status_code, upload_status]), [200, 400])
        self.assertLessEqual(self.used(), self.service.storage_limit)


if __name__ == '__main__':
    unittest.main()

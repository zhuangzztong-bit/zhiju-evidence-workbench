import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2]).resolve()
sys.path.insert(0, str(ROOT))
os.environ['SITE_NOTES_AI_ENABLED'] = 'false'
os.environ['SITE_SUBSCRIPTIONS_ENABLED'] = 'false'
import httpx
from website.app import create_app

MATERIALS = Path('D:/CodexWork/tmp/zhiju-v06-test/materials')


async def main():
    steps = []
    with tempfile.TemporaryDirectory(dir='D:/CodexWork/tmp/zhiju-v06-test') as folder:
        app = create_app(data_dir=folder, base_url='http://testserver')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver', headers={'Origin': 'http://testserver'}) as client:
            async def call(method, url, expected=200, **kwargs):
                response = await client.request(method, url, **kwargs)
                assert response.status_code == expected, (url, response.status_code, response.text[:200])
                steps.append({'method': method, 'operation': url.split('?')[0].replace(jid, '<job>') if 'jid' in locals() else url, 'status': response.status_code})
                return response
            response = await call('POST', '/api/auth/register', 201, json={'username': 'baseline_synthetic', 'password': 'Synthetic-Baseline-12345'})
            client.headers['X-CSRF-Token'] = response.json()['csrf_token']
            job = (await call('POST', '/api/jobs', 201, json={'title': '合成基线'})).json()['job']
            jid = job['id']
            for filename in ('thesis-main.docx', 'source-a.pdf', 'source-b.pdf', 'scan.pdf'):
                await call('POST', f'/api/jobs/{jid}/files?kind={filename.split(".")[-1]}&name={filename}', content=(MATERIALS / filename).read_bytes(), headers={'Content-Type': 'application/octet-stream'})
            await call('POST', f'/api/jobs/{jid}/run', 202, json={})
            deadline = time.monotonic() + 30
            while True:
                job = (await client.get(f'/api/jobs/{jid}')).json()['job']
                notes = job.get('source_notes', {})
                if job['status'] != 'running' and not any(n['status'] in ('queued', 'running') for n in notes.values()):
                    break
                assert time.monotonic() < deadline, 'baseline processing timed out'
                await asyncio.sleep(.05)
            assert job['status'] == 'ready', job['progress']
            assert len(job['citations']) == 6
            pages = []
            for source in job['sources']:
                response = await call('GET', f'/api/jobs/{jid}/sources/{source["id"]}/page/1/text')
                pages.append(hashlib.sha256(response.content).hexdigest())
            for format in ('html', 'csv', 'json', 'notes'):
                await call('GET', f'/api/jobs/{jid}/export?format={format}')
            await call('GET', f'/api/jobs/{jid}/reading-notes/export')
            await call('GET', '/api/health')
            result = {'source': str(ROOT), 'step_count': len(steps), 'status_sequence': [s['status'] for s in steps], 'citations': [{k:c.get(k) for k in ('id','kind','excerpt','cited_page','sentence','status')} for c in job['citations']], 'sources': [{k:s.get(k) for k in ('filename','file_sha256','page_count')} for s in job['sources']], 'note_status': sorted(n['status'] for n in job.get('source_notes',{}).values()), 'research_db_created': bool(list(Path(folder).rglob('research.sqlite3')))}
            OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps({'source': str(ROOT), 'steps': len(steps), 'citations': len(job['citations']), 'research_db_created': result['research_db_created']}))
        app.state.service.notes.close()


asyncio.run(main())

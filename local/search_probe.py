import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['SITE_NOTES_AI_ENABLED'] = 'false'
import httpx
from website.app import create_app


async def main():
    output = ROOT / 'artifacts' / f'search-live-{time.time_ns()}'
    output.mkdir()
    observations = {'source': 'OpenAlex via PyAlex, explicit public HTTP search',
                    'observed_at': datetime.now(timezone.utc).isoformat(), 'pages': [], 'checks': []}
    with tempfile.TemporaryDirectory(dir='D:/CodexWork/tmp/zhiju-v06-test') as folder:
        app = create_app(data_dir=folder, base_url='http://testserver')
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver', headers={'Origin': 'http://testserver'}) as client:
                registration = await client.post('/api/auth/register', json={'username': 'public_probe', 'password': 'Synthetic-Probe-12345', 'display_name': '公开检索合成测试'})
                registration.raise_for_status()
                client.headers['X-CSRF-Token'] = registration.json()['csrf_token']
                job = await client.post('/api/jobs', json={'title': '公开检索边界测试'})
                job.raise_for_status()
                base = f"/api/jobs/{job.json()['job']['id']}/research"
                query = {'query': 'Evidence of near-ambient superconductivity', 'year': 2023, 'open_access': False, 'page': 1}
                first = await client.post(base + '/search', json=query)
                first.raise_for_status()
                result = first.json()
                observations['pages'].append({'request': query, 'search': result['search'], 'rows': result['rows']})
                if result['search']['status'] != 'success':
                    observations['checks'].append({'status': 'unverified', 'reason': result['search']['error']})
                    return output, observations
                assert not list(Path(folder).rglob('research.sqlite3'))
                observations['checks'].append({'status': 'passed', 'name': '真实公开检索仅预览，不写业务库'})
                candidates = [row for row in result['rows'] if not row['errors'] and row['metadata']['doi']]
                assert candidates, 'Live response did not contain an importable DOI record'
                selected = candidates[0]
                saved = await client.post(base + '/imports/commit', json={'preview_id': result['preview_id'], 'selected': [{'candidate_id': selected['candidate_id'], 'decision': 'identity' if selected['batch_duplicates'] else 'new'}]})
                saved.raise_for_status()
                assert saved.json()['counts']['added'] == 1
                second_query = {**query, 'page': 2}
                second = await client.post(base + '/search', json=second_query)
                second.raise_for_status()
                page_two = second.json()
                observations['pages'].append({'request': second_query, 'search': page_two['search'], 'rows': page_two['rows']})
                observations['checks'].append({'status': 'passed' if page_two['search']['status'] == 'success' else 'unverified', 'name': '真实公开检索第二页', 'reason': page_two['search']['error']})
                ris = ('TY  - JOUR\nTI  - 合成 RIS 中的同 DOI 题录\nDO  - ' + selected['metadata']['doi'] + '\nDB  - 合成RIS回放\nER  -\n').encode()
                preview = await client.post(base + '/imports/ris/preview', content=ris)
                preview.raise_for_status()
                target = preview.json()['rows'][0]['duplicate']
                committed = await client.post(base + '/imports/commit', json={'preview_id': preview.json()['preview_id'], 'selected': [{'candidate_id': '1', 'decision': 'merge', 'target_work_id': target['id'], 'target_version': target['version']}]})
                committed.raise_for_status()
                assert committed.json()['counts']['merged'] == 1
                overview = await client.get(base + '/overview')
                overview.raise_for_status()
                works = overview.json()['works']
                assert len(works) == 1 and len(works[0]['provenance']) == 2 and works[0]['files'] == []
                observations['checks'].append({'status': 'passed', 'name': '真实检索收藏一项后RIS同DOI归并，保留双来源且无全文'})
                observations['saved_work'] = works[0]
        finally:
            app.state.service.notes.close()
    return output, observations


if __name__ == '__main__':
    output, observations = asyncio.run(main())
    (output / 'result.json').write_text(json.dumps(observations, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'artifact': str(output / 'result.json'), 'checks': observations['checks']}, ensure_ascii=False, indent=2))
